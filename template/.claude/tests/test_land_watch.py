#!/usr/bin/env python3
"""land_watch reads a land run's outcome: a lost job ends as LOST, a judged one as its LAND_RESULT line.

Job records are cut from live `gh api .../attempts/<n>/jobs` output: run 40906965306 attempt 1 (the runner killed
its worker before any step ran), run 40872523078 (land_run.ps1 judged the commit red) and run 41090216622 (the run
read `completed` while its job still read `in_progress` with no steps, between two HTTP 502s). Those runs predate the
hosted land: their land step carried the name the old workflow gave it, and the records here name it `Land`, which is
what `land.yml` calls it now.
"""
import contextlib
import io
import json
import os
import re
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'tools'))
_TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
if _TESTS_DIR not in sys.path:
    sys.path.insert(0, _TESTS_DIR)
from _git_fixture import commit_all as _commit_all  # noqa: E402
import land_watch

# watch runs the shared-checkout catch-up on LANDED; the watch cases below plant it so they never touch this checkout.
real_catch_up = land_watch.catch_up
catch_calls = []
land_watch.catch_up = lambda *a: (catch_calls.append(a), 'CATCH-UP planted')[1]
# The workflow this project declares as its main check, planted so no case reads the live adaptation.
declared = {'main_check': 'main_check.yml'}
_live_get = land_watch.adaptation.get
land_watch.adaptation.get = lambda claude_dir, key, *a, **kw: (
    declared[key] if key in declared else _live_get(claude_dir, key, *a, **kw))

LOST =[{"conclusion": "failure", "name": "land", "steps": []}]
CHECKOUT_FAILED = [{"conclusion": "failure", "name": "land", "steps": [
    {"conclusion": "success", "name": "Set up job"},
    {"conclusion": "failure", "name": "Check out the pushed commit"},
    {"conclusion": "skipped", "name": "Land"}]}]
JUDGED_RED = [{"conclusion": "failure", "steps": [
    {"conclusion": "success", "name": "Set up job"},
    {"conclusion": "success", "name": "Check out the pushed commit"},
    {"conclusion": "failure", "name": "Land"},
    {"conclusion": "success", "name": "Complete job"}]}]
STILL_RUNNING = [{"conclusion": None, "name": "land", "status": "in_progress", "steps": []}]
JUDGED_STEP_UNRECORDED = [{"conclusion": "failure", "name": "land", "status": "completed", "steps": [
    {"conclusion": "success", "name": "Check out the pushed commit"},
    {"conclusion": None, "name": "Land"}]}]
RED_LOG = 'land\tUNKNOWN STEP\t2026-10-30T18:10:21Z LAND_RESULT=red stage=close sha=%s branch=land/t1 :: no green close\n'

failures = []


def check(name, ok):
    print(('PASS ' if ok else 'FAIL ') + name)
    if not ok:
        failures.append(name)


LAND_TOOL = os.path.normpath(os.path.join(_TESTS_DIR, '..', 'tools', 'land_watch.py'))
_cli = __import__('subprocess').run([sys.executable, LAND_TOOL, '--help'], capture_output=True, text=True)
check('the CLI imports and prints its usage from its command line',
      _cli.returncode == 0 and 'usage' in _cli.stdout.lower())


def settled(jobs, log=(0, '', '')):
    """settle over `jobs` classified, with `log` as the `gh run view --log` reply."""
    land_watch.gh = lambda *a: log
    return land_watch.settle('1', 1, land_watch.classify(jobs))


check('a job with no step run is lost', land_watch.classify(LOST) == 'lost')
check('a failed checkout is lost', land_watch.classify(CHECKOUT_FAILED) == 'lost')
check('a red from land_run.ps1 is judged', land_watch.classify(JUDGED_RED) == 'judged')
check('a job still running is pending, not lost', land_watch.classify(STILL_RUNNING) == 'pending')
check('a lost read stays lost when its log carries no LAND_RESULT line', settled(LOST) == 'lost')
check('a run whose log carries LAND_RESULT is judged, though GitHub left its land step unrecorded',
      settled(JUDGED_STEP_UNRECORDED, log=(0, RED_LOG % ('a' * 40), '')) == 'judged')
check('a run whose log cannot be read is unread, never lost',
      settled(JUDGED_STEP_UNRECORDED, log=(1, '', 'gh: Server Error (HTTP 502)')) == 'unread')
check('no re-run path remains: land_watch has no retry and no MAX_ATTEMPTS',
      not hasattr(land_watch, 'retry') and not hasattr(land_watch, 'MAX_ATTEMPTS'))

PUSHED = 'a' * 40
REBASED = 'b' * 40
check('a green land reports its landed= sha when the runner rebased',
      land_watch.landed_of('green sha=%s branch=land/t1 landed=%s' % (PUSHED, REBASED), PUSHED) == REBASED)
check('a green land with no landed= field reports the pushed sha',
      land_watch.landed_of('green sha=%s branch=land/t1' % PUSHED, PUSHED) == PUSHED)


def run_watch(result_line, conclusion='success'):
    calls = []

    def fake_gh(*a):
        calls.append(a)
        if a[:2] == ('run', 'list'):
            return 0, json.dumps([{'databaseId': 7, 'headSha': PUSHED, 'status': 'completed',
                                   'conclusion': conclusion, 'attempt': 1}]), ''
        if a[:1] == ('api',):
            return 0, json.dumps({'jobs': LOST}), ''
        return 0, 'LAND_RESULT=%s\n' % result_line, ''
    land_watch.gh = fake_gh
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = land_watch.watch('land/t1', PUSHED, 1)
    return rc, buf.getvalue(), calls


rc, out, _ = run_watch('green sha=%s branch=land/t1 landed=%s' % (PUSHED, REBASED))
check('watch prints the landed= sha as its LANDED line', rc == 0 and out.splitlines()[-3] == 'LANDED ' + REBASED)
check('a land closes on the main check it still owes, by the landed sha and the command that reads its verdict',
      out.splitlines()[-1].startswith('MAIN CHECK PENDING') and 'main-check --sha ' + REBASED in out.splitlines()[-1])
declared['main_check'] = ''
rc, out, _ = run_watch('green sha=%s branch=land/t1 landed=%s' % (PUSHED, REBASED))
check('a project with no main check is told of none', rc == 0 and 'MAIN CHECK' not in out)
declared['main_check'] = 'main_check.yml'
FIXTURE_LOG = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'fixtures',
                                'land_close_log_excerpt.txt'), encoding='utf-8').read()  # cut from run 42795583929
TIME_LINE = ('land	Land	2026-11-10T10:58:17.5555200Z   harness_tests: close time: pool 2156.0s; '
             'alone retries 6, 1172.4s; load x3.7 (18118.0s over 4910.0s fastest, 529 of 529 proofs with history)\n')
GROWTH_LINE = ('land	Land	2026-11-11T18:40:01.0000000Z   harness_tests: close growth: '
               'test_a.py 187.3s vs at most 93.6s before (3 closes); test_b.py 46.0s vs at most 6.6s before '
               '(49 closes) (load-normalized)\n')


def watch_log(log, conclusion='success'):
    """watch over one completed run whose `gh run view --log` reply is `log`; the terminal line."""
    def fake_gh(*a):
        if a[:2] == ('run', 'list'):
            return 0, json.dumps([{'databaseId': 7, 'headSha': PUSHED, 'status': 'completed',
                                   'conclusion': conclusion, 'attempt': 1}]), ''
        if a[:1] == ('api',):
            return 0, json.dumps({'jobs': JUDGED_RED}), ''
        return 0, log, ''
    land_watch.gh = fake_gh
    land_watch.catch_up = lambda path=None: 'CATCH-UP planted'
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = land_watch.watch('land/t1', PUSHED, 1)
    return rc, [l for l in buf.getvalue().splitlines() if l.startswith(('LANDED', 'RED'))]


rc, lines = watch_log(FIXTURE_LOG)
check('a land log that parses: LANDED names the pushed sha when the result carries no landed= field',
      rc == 0 and lines == ['LANDED ' + PUSHED])
rc, lines = watch_log(FIXTURE_LOG.replace('LAND_RESULT', TIME_LINE + GROWTH_LINE + 'LAND_RESULT', 1))
check('a log that still carries a close wall, time and growth line adds none of them to LANDED',
      rc == 0 and lines == ['LANDED ' + PUSHED])
rc, lines = watch_log('LAND_RESULT=green sha=%s branch=land/t1\n' % PUSHED)
check('a log with only the result line prints LANDED', rc == 0 and lines == ['LANDED ' + PUSHED])
rc, lines = watch_log('LAND_RESULT=red stage=rebase sha=%s branch=land/t1 :: conflicts in notes.md\n' % PUSHED,
                      conclusion='failure')
check('a red names its stage line and nothing else',
      rc == 1 and lines == ['RED red stage=rebase sha=%s branch=land/t1 :: conflicts in notes.md' % PUSHED])

rc, out, calls = run_watch('', conclusion='cancelled')
check('a cancelled run is terminal: CANCELLED, never re-run as lost',
      rc == 1 and out.splitlines()[-1] == 'CANCELLED run 7' and not [c for c in calls if c[:2] == ('run', 'rerun')])


class _Spun(Exception):
    pass


def run_watch_short_sha(short):
    """watch given an abbreviated sha, as `git log --oneline` and a push line print it, over a green run whose
    headSha GitHub reports in full; a watch that never matches the run is stopped after a few polls."""
    lists = []

    def fake_gh(*a):
        if a[:2] == ('run', 'list'):
            lists.append(a)
            if len(lists) > 3:
                raise _Spun()
            return 0, json.dumps([{'databaseId': 7, 'headSha': PUSHED, 'status': 'completed',
                                   'conclusion': 'success', 'attempt': 1}]), ''
        return 0, 'LAND_RESULT=green sha=%s branch=land/t1\n' % PUSHED, ''
    land_watch.gh = fake_gh
    saved_sleep, land_watch.time.sleep = land_watch.time.sleep, lambda _s: None
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            rc = land_watch.watch('land/t1', short, 1)
    except _Spun:
        rc = 'spun'
    finally:
        land_watch.time.sleep = saved_sleep
    return rc, buf.getvalue()


rc, out = run_watch_short_sha(PUSHED[:9])
check('an abbreviated --sha finds its run and prints LANDED with the full sha, never polls to the timeout',
      rc == 0 and 'LANDED ' + PUSHED in out.splitlines())


def run_watch_jobs(replies):
    """watch over a completed red run whose job reads come back as `replies`, in order, the last one repeating: a
    reply is a jobs list or an HTTP 502 error text."""
    calls = []
    replies = list(replies)

    def fake_gh(*a):
        calls.append(a)
        if a[:2] == ('run', 'list'):
            return 0, json.dumps([{'databaseId': 7, 'headSha': PUSHED, 'status': 'completed',
                                   'conclusion': 'failure', 'attempt': 1}]), ''
        if a[:1] == ('api',):
            reply = replies.pop(0) if len(replies) > 1 else replies[0]
            return (1, '', reply) if isinstance(reply, str) else (0, json.dumps({'jobs': reply}), '')
        return 0, 'LAND_RESULT=red stage=close sha=%s branch=land/t1 :: no green close\n' % PUSHED, ''
    land_watch.gh = fake_gh
    saved_sleep, land_watch.time.sleep = land_watch.time.sleep, lambda _s: None
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            rc = land_watch.watch('land/t1', PUSHED, 1)
    finally:
        land_watch.time.sleep = saved_sleep
    return rc, buf.getvalue(), calls


BAD_GATEWAY = 'gh: Server Error (HTTP 502)'
rc, out, calls = run_watch_jobs([BAD_GATEWAY, STILL_RUNNING, BAD_GATEWAY, JUDGED_RED])
check('a 502 and a job still running between them never crash the watch or re-run a judged red',
      rc == 1 and out.splitlines()[-1].startswith('RED red stage=close')
      and not [c for c in calls if c[:2] == ('run', 'rerun')])
lost_calls = []


def lost_gh(*a):
    lost_calls.append(a)
    if a[:2] == ('run', 'list'):
        return 0, json.dumps([{'databaseId': 7, 'headSha': PUSHED, 'status': 'completed',
                               'conclusion': 'failure', 'attempt': 1}]), ''
    if a[:1] == ('api',):
        return 0, json.dumps({'jobs': LOST}), ''
    return 0, 'runner lost its worker\n', ''


land_watch.gh = lost_gh
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    rc = land_watch.watch('land/t1', PUSHED, 1)
check('a run whose job never ran ends at once as LOST, exit 1, and re-runs nothing',
      rc == 1 and buf.getvalue().splitlines()[-1].startswith('LOST run 7')
      and not [c for c in lost_calls if c[:2] == ('run', 'rerun')])
rc, out, calls = run_watch_jobs([JUDGED_STEP_UNRECORDED])
check('watch prints RED from the log when GitHub left the land step unrecorded, and re-runs nothing',
      rc == 1 and out.splitlines()[-1].startswith('RED red stage=close')
      and not [c for c in calls if c[:2] == ('run', 'rerun')])

def run_watch_unreadable(conclusion, jobs):
    """watch over one completed run whose `gh run view --log` fails (HTTP 502), on a fake clock: no real minutes pass."""
    import types
    now = [1000.0]
    fake_time = types.SimpleNamespace(time=lambda: now[0], sleep=lambda s: now.__setitem__(0, now[0] + s))

    def fake_gh(*a):
        if a[:2] == ('run', 'list'):
            return 0, json.dumps([{'databaseId': 7, 'headSha': PUSHED, 'status': 'completed',
                                   'conclusion': conclusion, 'attempt': 1}]), ''
        if a[:1] == ('api',):
            return 0, json.dumps({'jobs': jobs}), ''
        return 1, '', BAD_GATEWAY
    saved = land_watch.time
    land_watch.gh, land_watch.time = fake_gh, fake_time
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            rc = land_watch.watch('land/t1', PUSHED, 30)
    finally:
        land_watch.time = saved
    return rc, buf.getvalue(), (now[0] - 1000.0) / 60


rc, out, mins = run_watch_unreadable('success', [])
check('a green run whose log cannot be read is UNREAD and exit 2 once the log wait ends, never LANDED on the pushed sha',
      rc == 2 and out.splitlines()[-1].startswith('UNREAD') and 'LANDED' not in out and mins < 30)


def run_watch_log_late(reads_unready):
    """watch over one green run whose log reads empty `reads_unready` times, then holds its LAND_RESULT line, on a fake
    clock: GitHub publishes a run's log a while after the run completes."""
    import types
    now = [1000.0]
    fake_time = types.SimpleNamespace(time=lambda: now[0], sleep=lambda s: now.__setitem__(0, now[0] + s))
    left = [reads_unready]

    def fake_gh(*a):
        if a[:2] == ('run', 'list'):
            return 0, json.dumps([{'databaseId': 7, 'headSha': PUSHED, 'status': 'completed',
                                   'conclusion': 'success', 'attempt': 1}]), ''
        if a[:2] == ('run', 'view'):
            if left[0] > 0:
                left[0] -= 1
                return 0, '', ''
            return 0, 'land\tLand\tLAND_RESULT=green sha=%s branch=land/t1\n' % PUSHED, ''
        return 0, '', ''
    saved, saved_catch = land_watch.time, land_watch.catch_up
    land_watch.gh, land_watch.time, land_watch.catch_up = fake_gh, fake_time, lambda: 'CATCH-UP none'
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            rc = land_watch.watch('land/t1', PUSHED, 30)
    finally:
        land_watch.time, land_watch.catch_up = saved, saved_catch
    return rc, buf.getvalue()


rc, out = run_watch_log_late(1)
check('a green run whose log GitHub has not published yet is read again, and LANDED once its LAND_RESULT line shows',
      rc == 0 and 'LANDED' in out and 'UNREAD' not in out)
rc, out, mins = run_watch_unreadable('failure', LOST)
check('a red run whose log cannot be read is UNREAD and exit 2 at once, never polled to the timeout',
      rc == 2 and out.splitlines()[-1].startswith('UNREAD') and mins < 1)


def run_watch_clock(runs, sha, no_match_min=5, timeout_min=30, list_rc=0):
    """watch over a planted run list on a fake clock: each sleep advances it, so no real minutes pass."""
    import types
    now = [1000.0]
    fake_time = types.SimpleNamespace(time=lambda: now[0], sleep=lambda s: now.__setitem__(0, now[0] + s))

    def fake_gh(*a):
        if a[:2] == ('run', 'list'):
            return (list_rc, json.dumps(runs), '') if list_rc == 0 else (list_rc, '', 'boom')
        return 0, 'LAND_RESULT=green sha=%s branch=land/t1\n' % PUSHED, ''
    saved = land_watch.time
    land_watch.gh, land_watch.time = fake_gh, fake_time
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            rc = land_watch.watch('land/t1', sha, timeout_min, no_match_min)
    finally:
        land_watch.time = saved
    return rc, buf.getvalue(), (now[0] - 1000.0) / 60


OTHER_RUN = {'databaseId': 9, 'headSha': REBASED, 'status': 'completed', 'conclusion': 'success', 'attempt': 1}
rc, out, mins = run_watch_clock([OTHER_RUN], 'c' * 40)
lines = out.splitlines()
check('runs present and none match the sha: NO RUN prints once while polling and once at the exit, naming the shas seen',
      len([l for l in lines if l.startswith('NO RUN')]) == 2 and ('NO RUN matches ' + 'c' * 40) in out and REBASED in out)
check('runs present and none match: exit 2 after the window, not the full timeout',
      rc == 2 and lines[-1].startswith('NO RUN') and 5 <= mins < 7)
rc, out, mins = run_watch_clock([], 'c' * 40)
check('no runs at all keeps today\'s wait: TIMEOUT at the full timeout, no NO RUN line',
      rc == 2 and out.splitlines()[-1].startswith('TIMEOUT') and 'NO RUN' not in out and mins >= 30)
MINE = dict(OTHER_RUN, databaseId=10, headSha=PUSHED)
rc, out, mins = run_watch_clock([OTHER_RUN, MINE], PUSHED)
check('a sha that matches no run still lands when a matching run exists among others',
      rc == 0 and 'NO RUN' not in out)
rc, out, mins = run_watch_clock([], 'c' * 40, timeout_min=2, list_rc=1)
check('a failed list read is not a NO RUN', 'NO RUN' not in out and rc == 2)

rc, out, _ = run_watch('green sha=%s branch=land/t1 landed=%s' % (PUSHED, REBASED))
check('LANDED runs the catch-up and prints its line after LANDED',
      catch_calls and out.splitlines()[-3:-1] == ['LANDED ' + REBASED, 'CATCH-UP planted'])
del catch_calls[:]
run_watch('', conclusion='cancelled')
check('CANCELLED never runs the catch-up: the commits are not upstream yet', not catch_calls)

# --- no live close lines: the watch forwards nothing from a close log, whatever a runner left on this machine ----------
import subprocess as _sp
import tempfile as _tempfile

LIVE_DIR = _tempfile.mkdtemp(prefix='land_watch_live_')
LIVE_REPO = os.path.join(LIVE_DIR, 'primary')
_sp.run(['git', 'init', '-q', LIVE_REPO], check=True)
LOG_AT = os.path.join(LIVE_REPO, '.claude', 'worktrees', 'land-runner', '.claude', 'scratch', 'land_close.log')
os.makedirs(os.path.dirname(LOG_AT))
# The lines a close printed into the runner's log, as a land runner that ran the close teed them.
FAILED = 'FAIL 84.2s C:/r/.claude/tests/test_layer_closure.py'
FIRST = 'FIRST RED test_layer_closure.py at f3b2d7bd3 fix(close): retry order; next: fix this commit, or hand it to its owner\'s fix job'
with open(LOG_AT, 'w', encoding='utf-8', newline='') as f:
    f.write('LAND_CLOSE sha=%s branch=land/t1\n%s\n%s\n' % (PUSHED, FAILED, FIRST))


def run_watch_in_progress(polls=3):
    """watch run from the primary checkout over a run that reads in_progress for `polls` list calls, then completes
    green, on a fake clock."""
    import types
    now = [1000.0]
    lists = [0]

    def fake_gh(*a):
        if a[:2] == ('run', 'list'):
            lists[0] += 1
            status, conclusion = ('in_progress', None) if lists[0] <= polls else ('completed', 'success')
            return 0, json.dumps([{'databaseId': 7, 'headSha': PUSHED, 'status': status,
                                   'conclusion': conclusion, 'attempt': 1}]), ''
        return 0, 'LAND_RESULT=green sha=%s branch=land/t1\n' % PUSHED, ''
    saved = land_watch.time, land_watch.catch_up
    land_watch.gh = fake_gh
    land_watch.time = types.SimpleNamespace(time=lambda: now[0], sleep=lambda s: now.__setitem__(0, now[0] + s))
    land_watch.catch_up = lambda path=None: 'CATCH-UP planted'
    here, buf = os.getcwd(), io.StringIO()
    os.chdir(LIVE_REPO)
    try:
        with contextlib.redirect_stdout(buf):
            rc = land_watch.watch('land/t1', PUSHED, 60)
    finally:
        os.chdir(here)
        land_watch.time, land_watch.catch_up = saved
    return rc, buf.getvalue()


rc, out = run_watch_in_progress()
check('a close line the old runner log holds prints no LIVE line while the run runs', 'LIVE' not in out)
check('... and the verdict lines stay: LANDED, then the catch-up line',
      rc == 0 and out.splitlines()[-3:-1] == ['LANDED ' + PUSHED, 'CATCH-UP planted'])
check('the live reader and the close-fact reader are gone from land_watch',
      not any(hasattr(land_watch, name) for name in ('LiveClose', 'live_close', 'close_log_path', 'close_facts_of',
                                                     'pre_existing_of', 'LIVE_POLL_S')))

# --- catch-up: real git, a bare origin, a clone as the shared checkout `s`, a peer clone `p` that pushes ----------
# The fixtures are built once and copied per case; the cases run on threads, since each is git spawns.
import itertools
import shutil
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor

from _case_pool import _jobs as _case_jobs, _budget as _case_budget

TMP = tempfile.mkdtemp(prefix='land_watch_')
os.environ['GIT_SEQUENCE_EDITOR'] = 'true'
# land_watch's own merge commits, and the proof runner's git has no identity.
os.environ.update({'GIT_%s_%s' % (who, what): 't' for who in ('AUTHOR', 'COMMITTER') for what in ('NAME', 'EMAIL')})


def g(cwd, *args):
    r = subprocess.run(['git', '-C', str(cwd), '-c', 'user.name=t', '-c', 'user.email=t@t',
                        '-c', 'commit.gpgsign=false', *args], capture_output=True, text=True)
    return r.stdout.strip()


def put(cwd, name, text):
    with open(os.path.join(cwd, name), 'w', newline='\n') as f:
        f.write(text)


def commit(cwd, name, text):
    put(cwd, name, text)
    return _commit_all(cwd, 'add ' + name)


def head(cwd):
    return g(cwd, 'rev-parse', 'HEAD')


def read(*parts):
    with open(os.path.join(*parts)) as f:
        return f.read()


def pick(p, s, rev):
    """cherry-pick `rev` from the shared checkout onto the peer's branch and push it: the rebased land."""
    g(p, 'fetch', '-q', s, rev)
    g(p, 'cherry-pick', 'FETCH_HEAD')
    g(p, 'push', '-q', 'origin', 'main')


def peer_pushes(p, name, text):
    commit(p, name, text)
    g(p, 'push', '-q', 'origin', 'main')


def template():
    """origin.git at `base` (f.txt, g.txt), the shared checkout `s` cloned from it, and the peer clone `p`."""
    root = os.path.join(TMP, 'tpl')
    origin, s, p = (os.path.join(root, x) for x in ('origin.git', 's', 'p'))
    os.makedirs(root)
    subprocess.run(['git', 'init', '-q', '--bare', '-b', 'main', origin], check=True)
    subprocess.run(['git', 'clone', '-q', origin, p], check=True, capture_output=True)
    g(p, 'checkout', '-q', '-b', 'main')
    commit(p, 'f.txt', 'base\n')
    commit(p, 'g.txt', 'base\n')
    g(p, 'push', '-q', 'origin', 'main')
    subprocess.run(['git', 'clone', '-q', origin, s], check=True, capture_output=True)
    g(s, 'remote', 'set-head', 'origin', 'main')
    return root


def jmodot_template(plain):
    """`plain` plus a Jmodot repo: the peer has pushed a gitlink at its commit `second`; `s` holds Jmodot at `first`."""
    root = os.path.join(TMP, 'tplj')
    shutil.copytree(plain, root)
    for x in ('s', 'p'):
        g(os.path.join(root, x), 'remote', 'set-url', 'origin', os.path.join(root, 'origin.git'))
    jm = os.path.join(root, 'jm')
    subprocess.run(['git', 'init', '-q', '-b', 'master', jm], check=True)
    first = commit(jm, 'j.txt', '1\n')
    second = commit(jm, 'j.txt', '2\n')
    subprocess.run(['git', 'clone', '-q', jm, os.path.join(root, 'sj')], check=True, capture_output=True)
    g(os.path.join(root, 'sj'), 'reset', '-q', '--hard', first)
    p = os.path.join(root, 'p')
    g(p, 'update-index', '--add', '--cacheinfo', '160000,%s,Jmodot' % second)
    g(p, 'commit', '-q', '-m', 'pointer')
    g(p, 'push', '-q', 'origin', 'main')
    return root, second


_n = itertools.count()
PLAIN = template()
JMODOT, SECOND = jmodot_template(PLAIN)


def world(tpl=PLAIN):
    root = os.path.join(TMP, 'w%d' % next(_n))
    shutil.copytree(tpl, root)
    origin = os.path.join(root, 'origin.git')
    for x in ('s', 'p'):
        g(os.path.join(root, x), 'remote', 'set-url', 'origin', origin)
    s = os.path.join(root, 's')
    if tpl is JMODOT:
        shutil.move(os.path.join(root, 'sj'), os.path.join(s, 'Jmodot'))
    return s, os.path.join(root, 'p')


def moves_behind_keeping_dirty():
    s, p = world()
    peer_pushes(p, 'a.txt', 'a\n')
    put(s, 'notes.txt', 'peer dirty\n')
    line = real_catch_up(s)
    return head(s) == head(p) and os.path.exists(os.path.join(s, 'notes.txt')) and line.startswith('CATCH-UP moved')


def keep_resets_patch_equivalent():
    s, p = world()
    commit(s, 'a.txt', 'a\n')
    peer_pushes(p, 'b.txt', 'b\n')
    pick(p, s, 'HEAD')
    put(s, 'notes.txt', 'peer dirty\n')
    put(s, 'g.txt', 'peer edit\n')
    line = real_catch_up(s)
    return (head(s) == head(p) and read(s, 'g.txt') == 'peer edit\n' and os.path.exists(os.path.join(s, 'notes.txt'))
            and line.startswith('CATCH-UP moved'))


def merges_a_local_commit_keeping_dirty():
    s, p = world()
    mine = commit(s, 'mine.txt', 'mine\n') and head(s)
    peer_pushes(p, 'a.txt', 'a\n')
    put(s, 'g.txt', 'peer edit\n')
    line = real_catch_up(s)
    return (line.startswith('CATCH-UP moved') and g(s, 'rev-parse', 'HEAD^1', 'HEAD^2').split() == [mine, head(p)]
            and read(s, 'a.txt') == 'a\n' and read(s, 'g.txt') == 'peer edit\n')


def stays_on_a_conflict_and_names_the_file():
    s, p = world()
    commit(s, 'f.txt', 'mine\n')
    peer_pushes(p, 'f.txt', 'theirs\n')
    before = head(s)
    line = real_catch_up(s)
    return 'not moved' in line and 'f.txt' in line and head(s) == before and not g(s, 'status', '--porcelain')


def a_refused_merge_leaves_no_merge_open():
    s, p = world()
    commit(s, 'mine.txt', 'mine\n')
    peer_pushes(p, 'f.txt', 'theirs\n')
    put(s, 'f.txt', 'my dirty edit\n')
    before = head(s)
    line = real_catch_up(s)
    return ('refused' in line and head(s) == before and read(s, 'f.txt') == 'my dirty edit\n'
            and not os.path.exists(os.path.join(s, '.git', 'MERGE_HEAD')))


def moves_past_a_local_merge_commit():
    s, p = world()
    g(s, 'checkout', '-q', '-b', 'side')
    commit(s, 'x.txt', 'x\n')
    g(s, 'checkout', '-q', 'main')
    commit(s, 'a.txt', 'a\n')
    g(s, 'merge', '-q', '--no-ff', '-m', 'merge side', 'side')
    for n in ('x.txt', 'a.txt'):
        pick(p, s, g(s, 'log', '-1', '--format=%H', '--grep=add ' + n))
    peer_pushes(p, 'b.txt', 'b\n')
    return real_catch_up(s).startswith('CATCH-UP moved') and read(s, 'b.txt') == 'b\n' and read(s, 'x.txt') == 'x\n'


def stays_staged_index():
    s, p = world()
    peer_pushes(p, 'a.txt', 'a\n')
    put(s, 'staged.txt', 's\n')
    g(s, 'add', 'staged.txt')
    before = head(s)
    return 'staged' in real_catch_up(s) and head(s) == before


def stays_off_default_branch():
    s, p = world()
    peer_pushes(p, 'a.txt', 'a\n')
    g(s, 'checkout', '-q', '-b', 'side')
    before = head(s)
    return 'side' in real_catch_up(s) and head(s) == before


def stays_mid_rebase():
    s, p = world()
    peer_pushes(p, 'a.txt', 'a\n')
    g(s, 'rebase', '-i', '--exec', 'false', 'HEAD~1')
    before = head(s)
    return 'in progress' in real_catch_up(s) and head(s) == before


def stays_mid_merge():
    s, p = world()
    peer_pushes(p, 'a.txt', 'a\n')
    g(p, 'checkout', '-q', '-b', 'other', 'HEAD~1')
    commit(p, 'c.txt', 'c\n')
    g(p, 'push', '-q', 'origin', 'other')
    g(s, 'fetch', '-q', 'origin')
    g(s, 'merge', '--no-commit', '--no-ff', 'origin/other')
    before = head(s)
    return 'in progress' in real_catch_up(s) and head(s) == before


def refuses_to_overwrite_on_ff():
    s, p = world()
    commit(p, 'f.txt', 'upstream\n')
    g(p, 'push', '-q', 'origin', 'main')
    put(s, 'f.txt', 'my dirty edit\n')
    before = head(s)
    return 'refused' in real_catch_up(s) and head(s) == before and read(s, 'f.txt') == 'my dirty edit\n'


def refuses_to_overwrite_on_keep_reset():
    s, p = world()
    commit(s, 'a.txt', 'a\n')
    commit(p, 'f.txt', 'upstream\n')
    g(p, 'push', '-q', 'origin', 'main')
    pick(p, s, 'HEAD')
    put(s, 'f.txt', 'my dirty edit\n')
    before = head(s)
    return 'refused' in real_catch_up(s) and head(s) == before and read(s, 'f.txt') == 'my dirty edit\n'


def jmodot_fast_forwards():
    s, _ = world(JMODOT)
    real_catch_up(s)
    return head(os.path.join(s, 'Jmodot')) == SECOND


def jmodot_dirty_left():
    s, _ = world(JMODOT)
    put(os.path.join(s, 'Jmodot'), 'j.txt', 'dirty\n')
    line = real_catch_up(s)
    return head(os.path.join(s, 'Jmodot')) != SECOND and [l for l in line.splitlines() if 'Jmodot' in l] == [
        'Jmodot left: dirty']


def jmodot_off_master_left():
    s, _ = world(JMODOT)
    g(os.path.join(s, 'Jmodot'), 'checkout', '-q', '-b', 'feature')
    return head(os.path.join(s, 'Jmodot')) != SECOND and 'feature' in real_catch_up(s)


# main-check: the landing session reads the main check that covers its landed sha.
MC_SESSION = 'https://claude.ai/code/session_planted'
MC_TIP = 'c' * 40


def mc_doc(outcome='red', stage='finalize', checked=MC_TIP, rows=()):
    return {'checkedTo': checked, 'run': {'outcome': outcome, 'stage': stage, 'end': '2026-11-29T00:11:41Z'},
            'rows': list(rows)}


def mc_row(name, session=MC_SESSION, cleared=None, platform='windows'):
    return {'name': name, 'session': session, 'clearedAt': cleared, 'platform': platform,
            'firstSeen': '2026-12-01T00:00:00Z'}


def mc_verdict(doc, contains=True):
    return land_watch.main_check_verdict('a' * 40, doc, lambda sha, tip: contains, MC_SESSION)


def mc_other_rows(line, count):
    """Whether `line` counts `count` other open rows and names the command that lists them, listing none inline."""
    return (bool(re.search(r'\b%d other open row' % count, line))
            and 'python3 .claude/scripts/main_check.py --rows.' in line
            and not any(ln.startswith('OTHER ') for ln in line.splitlines()))


def mc_waits_until_the_check_covers_the_sha():
    return (mc_verdict(mc_doc(), contains=False) is None and mc_verdict(None) is None
            and mc_verdict(mc_doc(checked=None)) is None)


def mc_green_exits_0():
    return mc_verdict(mc_doc(outcome='green'))[1] == 0


def mc_a_live_later_run_keeps_the_finished_verdict():
    line, code = mc_verdict(mc_doc(outcome=None, stage='close', rows=[mc_row('test_a.py')]))
    return code == 1 and 'test_a.py' in line


def mc_red_naming_this_session_exits_1_with_its_rows():
    line, code = mc_verdict(mc_doc(rows=[mc_row('test_a.py'), mc_row('test_b.py', session='other'),
                                         mc_row('test_c.py', cleared='2026-11-29T01:00:00Z')]))
    return code == 1 and 'test_a.py' in line and 'test_b.py' not in line and 'test_c.py' not in line \
        and 'main_check.py --rows --session ' + MC_SESSION in line and mc_other_rows(line, 1)


def mc_other_open_rows_are_counted_without_next_steps():
    """A baseline lane's row, a gate row no commit claims and an ended session's row are counted with the `--rows`
    command, not listed inline and given no next step; a cleared row is not counted."""
    line, code = mc_verdict(mc_doc(outcome='green', rows=[
        mc_row('test_lane.py', session=None, platform='linux'), mc_row('Gate.Test', session=None),
        mc_row('test_peer.py', session='ended'), mc_row('test_done.py', session=None, cleared='2026-12-02T00:00:00Z')]))
    return code == 0 and line.splitlines()[0].startswith('MAIN CHECK green') and mc_other_rows(line, 3) \
        and not any(name in line for name in ('test_lane.py', 'Gate.Test', 'test_peer.py', 'test_done.py')) \
        and 'harness_tests.py --proofs-for' not in line and 'under `wsl`' not in line


def mc_a_linux_row_names_the_lane_step_off_linux_and_the_rerun_on_linux():
    main_check = land_watch._main_check()
    real = main_check.platform_name
    lane = mc_row('test_lane.py', platform='linux')
    try:
        main_check.platform_name = lambda: 'windows'
        linux, _ = mc_verdict(mc_doc(rows=[lane]))
        local, _ = mc_verdict(mc_doc(rows=[mc_row('test_a.py')]))
        both, _ = mc_verdict(mc_doc(rows=[mc_row('test_a.py'), lane]))
        main_check.platform_name = lambda: 'linux'
        on_linux, _ = mc_verdict(mc_doc(rows=[lane]))
    finally:
        main_check.platform_name = real
    return 'under `wsl`' in linux and 'harness_tests.py --proofs-for' not in linux \
        and 'harness_tests.py --proofs-for' in local and 'under `wsl`' not in local \
        and 'harness_tests.py --proofs-for' in both and 'under `wsl`' in both \
        and 'harness_tests.py --proofs-for' in on_linux and 'under `wsl`' not in on_linux


def mc_a_red_in_a_range_two_sessions_share_is_red_for_each():
    line, code = mc_verdict(mc_doc(rows=[mc_row('test_a.py', session='other ' + MC_SESSION)]))
    return code == 1 and line.startswith('MAIN CHECK red') and 'test_a.py' in line and 'other open row' not in line


def mc_red_names_the_rerun_and_green_does_not():
    red, _ = mc_verdict(mc_doc(rows=[mc_row('test_a.py')]))
    green, _ = mc_verdict(mc_doc(outcome='green'))
    return 'harness_tests.py --proofs-for' in red and 'harness_tests.py --proofs-for' not in green


def mc_red_naming_only_other_sessions_exits_0():
    line, code = mc_verdict(mc_doc(rows=[mc_row('test_b.py', session='other'),
                                         mc_row('test_lane.py', session=None, platform='linux')]))
    return code == 0 and line.splitlines()[0].startswith('MAIN CHECK green') and mc_other_rows(line, 2) \
        and 'test_b.py' not in line and 'test_lane.py' not in line \
        and 'harness_tests.py --proofs-for' not in line and 'under `wsl`' not in line


def mc_a_sha_that_names_no_session_is_never_green_over_open_rows():
    """No row can match a commit without a session, so with rows open the verdict cannot say they are not its own."""
    verdict = lambda rows: land_watch.main_check_verdict('a' * 40, mc_doc(rows=rows), lambda sha, tip: True, None)
    line, code = verdict([mc_row('test_a.py')])
    return code == 1 and 'green' not in line and mc_other_rows(line, 1) and verdict([])[1] == 0


MC_MAIN = 'd' * 40


def mc_a_sha_main_does_not_hold_exits_2_naming_the_landed_sha():
    """A land that rebased gives the commit a new sha, so a check never covers the pushed one: waiting on it ends only
    at the timeout. Main not holding the sha says so at once."""
    held = {('a' * 40, MC_TIP): False, ('a' * 40, MC_MAIN): False}
    line, code = land_watch.main_check_verdict('a' * 40, mc_doc(), lambda sha, tip: held[(sha, tip)], MC_SESSION,
                                               main=MC_MAIN)
    return code == 2 and 'LANDED' in line


def mc_a_landed_sha_the_check_has_not_reached_waits():
    held = {('a' * 40, MC_TIP): False, ('a' * 40, MC_MAIN): True}
    return land_watch.main_check_verdict('a' * 40, mc_doc(), lambda sha, tip: held[(sha, tip)], MC_SESSION,
                                         main=MC_MAIN) is None




CASES = [
    ('main-check: waits while no finished check covers the landed sha', mc_waits_until_the_check_covers_the_sha),
    ('main-check: a green check exits 0', mc_green_exits_0),
    ('main-check: a red check naming this session exits 1 and names only its open rows',
     mc_red_naming_this_session_exits_1_with_its_rows),
    ('main-check: a red check naming only other sessions exits 0, counting their rows with the --rows command '
     'and no next step', mc_red_naming_only_other_sessions_exits_0),
    ('main-check: open rows no session owns (a lane row, an unclaimed gate row, an ended session\'s) are counted '
     'under a green verdict with the --rows command and no next step',
     mc_other_open_rows_are_counted_without_next_steps),
    ('main-check: a linux row read off Linux names the baseline lane step and no local rerun; a local row, and a '
     'linux row read on Linux, name the runner rerun',
     mc_a_linux_row_names_the_lane_step_off_linux_and_the_rerun_on_linux),
    ('main-check: a red line names the runner rerun of each red proof; a green line does not',
     mc_red_names_the_rerun_and_green_does_not),
    ("a red in a range two sessions landed is red for each of them", mc_a_red_in_a_range_two_sessions_share_is_red_for_each),
    ('main-check: a live later run keeps the finished verdict for the covered sha',
     mc_a_live_later_run_keeps_the_finished_verdict),
    ('main-check: a sha main does not hold exits 2 at once, naming the landed sha to pass',
     mc_a_sha_main_does_not_hold_exits_2_naming_the_landed_sha),
    ('main-check: a sha that names no session is never green while rows are open',
     mc_a_sha_that_names_no_session_is_never_green_over_open_rows),
    ('main-check: a landed sha no finished check covers yet keeps waiting', mc_a_landed_sha_the_check_has_not_reached_waits),
    ('behind with no local commits: fast-forwards and keeps an unrelated dirty file', moves_behind_keeping_dirty),
    ('diverged, every local commit upstream by patch: keep-resets onto origin, keeping uncommitted edits',
     keep_resets_patch_equivalent),
    ('a local commit not upstream: merges origin into it and keeps an unrelated dirty file', merges_a_local_commit_keeping_dirty),
    ('a local commit that conflicts with origin: nothing moves, and the line names the file', stays_on_a_conflict_and_names_the_file),
    ('a merge git refuses over a dirty file: nothing moves and no merge stays open', a_refused_merge_leaves_no_merge_open),
    ('a local merge commit, which git cherry skips: merges origin in', moves_past_a_local_merge_commit),
    ('a staged index (a peer may be mid-commit): nothing moves', stays_staged_index),
    ('a branch other than the default: nothing moves', stays_off_default_branch),
    ('a rebase in progress: nothing moves', stays_mid_rebase),
    ('a merge in progress: nothing moves', stays_mid_merge),
    ('behind, a dirty file the fast-forward would overwrite: git refuses, edit kept, nothing forced',
     refuses_to_overwrite_on_ff),
    ('diverged, a dirty file the keep-reset would overwrite: git refuses, edit kept, nothing forced',
     refuses_to_overwrite_on_keep_reset),
    ('Jmodot clean, on master, behind the new pointer: fast-forwarded', jmodot_fast_forwards),
    ('Jmodot dirty: left, one line says why', jmodot_dirty_left),
    ('Jmodot on a branch other than master: left, one line says why', jmodot_off_master_left),
]


def run_case(case):
    try:
        return bool(case[1]())
    except Exception as err:
        print('  %s: %s' % (case[1].__name__, err))
        return False


with _case_budget(_case_jobs(None)) as width, ThreadPoolExecutor(max_workers=width) as pool:
    for case, ok in zip(CASES, pool.map(run_case, CASES)):
        check(case[0], ok)

shutil.rmtree(TMP, ignore_errors=True)

if failures:
    print('\n%d FAILED' % len(failures))
    sys.exit(1)
print('\nall passed')
