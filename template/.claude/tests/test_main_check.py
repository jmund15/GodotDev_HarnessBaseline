"""Proof: the main check (`.claude/scripts/main_check.py`) proves a landed range on `main` and records its verdict as
rows on the `main-check-state` branch (reference/rules/harness_land_and_close.md §Land and main check).

Two kinds of case, split at the boundary each one decides on:

* Planted facts (`StageCase`): a verdict, a row, the gate's exit mapping, the gate-owed table, the health line and what
  the close selects, runs, records and holds are decided from records and git facts the case plants, so a case runs
  the stage in this process (gate and finalize as their functions, the close through the CLI) on a local repository
  with no remote. The state the stages read and push is held in memory (`load_state` and `update_state` are the
  seams), the child a stage starts (the project's pytest, the declared gate command) replays a planted plan through
  `main_check.run_logged` unless the case names it `live`.
* Live (`MainCheckCase`): one case per real transport, on a repository whose `origin` is a bare `file://` remote under a
  temp root (nothing reaches the network or the real `origin`): the state fetch (a missing branch included) and the
  push with its lease, a lost lease, the CLI with its console encoding
  and a planted `pwsh` gate, and the whole run's chain from one range to the next. Two live cases need no repository
  and are plain TestCases: a real child ended at its cap (`RunLogged`) and a `gh` .cmd shim (`GhRead`).

The repository and its remote (with a seeded state branch) are built once and copied per case. A case's git is the
subject's own: the remote reads the case repository's objects, so a land is a ref write rather than a `git push`, and
in a checkout with no `.gitmodules` the close's `git submodule update` (a shell script on Windows, seconds per call)
answers in process; the submodule case runs it for real.

    python3 .claude/tests/test_main_check.py
"""
import contextlib
import copy
import io
import json
import os
import re
import shutil
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
from xml.etree import ElementTree

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from _harness_repo_case import RepoCase, ROOT, runner as harness_tests  # noqa: E402
import _git_fixture  # noqa: E402
from _hook_call import copy_repo  # noqa: E402
from _inprocess_hook import run_hook  # noqa: E402

SCRIPT = ROOT / '.claude' / 'scripts' / 'main_check.py'
sys.path.insert(0, str(SCRIPT.parent))
import main_check  # noqa: E402
from _git_run import GitResult  # noqa: E402
from _proof_runner import attempt as proof_attempt  # noqa: E402

REAL_RUN_LOGGED = main_check.run_logged
REAL_PROCESS_TREE = main_check.ProcessTree
REAL_REMOTE_GIT = main_check.remote_git
FIXTURES = HERE / 'fixtures' / 'main_check'
PLATFORM = 'windows' if os.name == 'nt' else 'linux' if sys.platform.startswith('linux') else 'macos'
JOB_MINUTES = 777
EXIT_CODES = {'PASS': 0, 'FAIL': 1, 'INVALID': 2, 'WARN': 3, 'BLOCKED': 4, 'INCOMPLETE': 6, 'BUSY': 7,
              'CONTENTION': 8, 'HANG': 124}
GATE_ARGV = ['pwsh', '-NoProfile', '-File', '.claude/scripts/planted_gate.ps1', '-NoBaselineUpdate', '-RetryOnly']
GATE_OUTPUTS = ['out/baseline.json', 'out/durations.json']
ADAPTATION = '.claude/skills/project_subsystems/adaptation.json'
SUB_ENV = {'MAIN_CHECK_WORKERS': '0', 'GIT_CONFIG_COUNT': '1', 'GIT_CONFIG_KEY_0': 'protocol.file.allow', 'GIT_CONFIG_VALUE_0': 'always'}

WORKFLOW = """name: main-check
on:
  push:
    branches: [main]
  workflow_dispatch:
jobs:
  check:
    runs-on: ${{ fromJSON(vars.MAIN_CHECK_RUNNER) }}
    timeout-minutes: %d
    steps:
      - run: python3 .claude/scripts/main_check.py close
""" % JOB_MINUTES

BASELINE_SLUG = 'example-org/BaselineRepo'
BASELINE_SHA = '2caaab4e5d6c80520127847e0aab8e8b6661a1ce'

GATE_STUB = r'''[CmdletBinding()]
param([string] $Repo = '', [switch] $NoBaselineUpdate, [switch] $RetryOnly, [switch] $NoReuse, [switch] $StaticOnly,
      [int] $WaitSec = 1800, [switch] $Detach)
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$root = (& git rev-parse --show-toplevel).Trim()
$scratch = Join-Path $root '.claude/scratch'
$plan = @(Get-Content -Raw (Join-Path $scratch 'gate_plan.json') | ConvertFrom-Json)
$calls = Join-Path $scratch '@NAME@_calls.txt'
$n = if (Test-Path $calls) { @(Get-Content $calls).Count } else { 0 }
Add-Content $calls (($PSBoundParameters.Keys | Sort-Object) -join ',')
$step = $plan[[Math]::Min($n, $plan.Count - 1)]
if ($step.sleep) { Start-Sleep -Seconds $step.sleep }
foreach ($line in ($step.stdout -split "`n")) { Write-Output $line }
exit ([int] $step.exit)
'''


def fixture_lines(name):
    return [l for l in (FIXTURES / name).read_text(encoding='utf-8').splitlines() if not l.startswith('#')]


def iso(seconds_ago=0):
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(time.time() - seconds_ago))


def write_junit(record, path):
    """The junit file a pytest run of `record` leaves: a case per proof that ran, a failing one per red file, an xfail
    skip per quarantined entry that failed (`main_check.close_record` reads these)."""
    red = {r['proof']: r for r in record.get('red', [])}
    suite = ElementTree.Element('testsuite', name='pytest')

    def case(name):
        return ElementTree.SubElement(suite, 'testcase', classname='x', name='case', file='.claude/tests/' + name)

    for name in record.get('proofs', []):
        if name not in red:
            case(name)
    for name, row in red.items():
        ElementTree.SubElement(case(name), 'failure', message=row['detail'])
    for name, how in record.get('quarantine', {}).items():
        if how == 'failed':
            ElementTree.SubElement(case(name), 'skipped', type='pytest.xfail', message='q')
    root = ElementTree.Element('testsuites')
    root.append(suite)
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    ElementTree.ElementTree(root).write(path, encoding='utf-8')


class MainCheckCase(RepoCase):
    """A live case: a repository, a bare `file://` remote with a seeded state branch, the stages' own git."""
    live = ()  # the children ('close': pytest, 'gate': the gate command) that run as real processes, not planted plans

    def seed_repo(self):
        super().seed_repo()
        self.write('.github/workflows/main_check.yml', WORKFLOW)
        self.write('.claude/scripts/planted_gate.ps1', GATE_STUB.replace('@NAME@', 'gate'))
        self.declare_gate()
        self.write('.claude/tests/test_main_check_planted.py', 'print("planted proof ran")\n')
        self.write('.gitignore', '.claude/scratch/\n/stamp.json\n/slots/\n/harness_*\n*.lock\n')
        self.commit('planted main check inputs')
        self.base = self.head()
        # The remote and its state branch are built here once with the repository; each live case copies both.
        self.remote = self.repo.parent / 'origin.git'
        _git_fixture.init_repo(self.remote, bare=True)
        self.git('config', 'remote.origin.url', self.remote.as_uri())
        self.move_ref(self.remote, 'refs/heads/main', self.base)  # a case's remote reads its repository's objects (`setUp`)
        self.git('update-ref', main_check.ORIGIN_MAIN, self.base)
        MainCheckCase.seed_state(self, self.base)  # shared by the planted subclass, whose own `seed_state` plants nothing remote

    def setUp(self):
        super().setUp()
        self.aux = tempfile.TemporaryDirectory(prefix='main_check_aux_')
        self.addCleanup(self.aux.cleanup)
        self.remote = Path(self.aux.name) / 'origin.git'
        copy_repo(type(self)._template()[0].parent / 'origin.git', self.remote)
        # The remote reads the case repository's objects, so a landed commit reaches it by a ref write (`push`).
        (self.remote / 'objects' / 'info' / 'alternates').write_text(str(self.repo / '.git' / 'objects') + '\n',
                                                                      encoding='utf-8', newline='\n')
        config = self.repo / '.git' / 'config'
        config.write_text(re.sub(r'(?m)^\turl = .*$', lambda _: '\turl = ' + self.remote.as_uri(),
                                 config.read_text(encoding='utf-8')), encoding='utf-8', newline='\n')
        self.plant_seams()
        patch.object(main_check, 'remote_git', self.remote_git).start()
        self.gate_runs, self.caps = [], []
        self.tips = [self.base]

    def plant_seams(self):
        """What no case here decides on: the git config a file:// submodule clone needs and the children a stage starts (a
        planted plan answers)."""
        patch.dict(os.environ, SUB_ENV).start()
        patch.object(main_check, 'run_logged', self.run_child).start()

    def declare_gate(self, declared=True, **main):
        """Plant the project's `gate_cadence.main`: no keyword is the stub's own declaration, a None value drops that field,
        `declared=False` declares no gate."""
        gate = dict({'command': GATE_ARGV, 'retry_exits': [7, 8, 124], 'outputs': GATE_OUTPUTS}, **main)
        gate = {k: v for k, v in gate.items() if v is not None}
        self.write(ADAPTATION, json.dumps({'gate_cadence': {'main': gate}} if declared else {}))

    def redeclare(self, **kwargs):
        """Land a changed gate declaration and start the state at it."""
        self.declare_gate(**kwargs)
        self.commit_as('declare the gate')
        self.push()
        self.seed_state(self.head())

    @contextlib.contextmanager
    def variant(self, label):
        try:
            yield
        except AssertionError as exc:
            raise AssertionError('[%s] %s' % (label, exc)) from None

    def head(self):
        return _git_fixture.branch_sha(self.repo)

    def move_ref(self, git_dir, ref, sha):
        """Point `ref` at `sha` by writing its loose file, as `update-ref` does in a files-backend repository."""
        if (Path(git_dir) / 'reftable').exists():
            subprocess.run(['git', '--git-dir', str(git_dir), 'update-ref', ref, sha], check=True, capture_output=True)
            return
        path = Path(git_dir, *ref.split('/'))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(sha + '\n', encoding='utf-8', newline='\n')

    def push(self):
        """What `git push origin HEAD:refs/heads/main` leaves: the remote's `main` and the local `origin/main` at HEAD.
        The remote already reads this repository's objects, so no pack moves."""
        sha = self.head()
        self.move_ref(self.remote, 'refs/heads/main', sha)
        self.move_ref(self.repo / '.git', main_check.ORIGIN_MAIN, sha)
        return sha

    def remote_git(self, repo, *args, **kwargs):
        """`main_check.remote_git`, except a submodule update in a checkout with no `.gitmodules`: there `git submodule`,
        a shell script on Windows, costs seconds and has nothing to update. The submodule case runs it for real."""
        if args[0] == 'submodule' and not (Path(repo) / '.gitmodules').exists():
            return GitResult(0, b'', b'')
        return REAL_REMOTE_GIT(repo, *args, **kwargs)

    def commit_as(self, message, session=None, **files):
        for rel, text in files.items():
            self.write(rel.replace('__', '/'), text)
        return _git_fixture.commit_all(self.repo, message + ('\n\nClaude-Session: ' + session if session else ''))

    def land(self, message='landed', session=None, **files):
        self.commit_as(message, session, **files)
        sha = self.push()
        self.tips.append(sha)
        return sha

    def plumb(self, args, text=None):
        result = subprocess.run(['git', '-C', str(self.repo), *args], input=None if text is None else text.encode(),
                                capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.decode().strip()

    def state_doc(self, checked_to, rows=(), run=None, full='fresh'):
        """A state document; `full` is the last full pass's record, by default one that proved `checked_to` just now,
        and None plants a state no full pass has written."""
        doc = {'version': 1, 'checkedTo': checked_to, 'run': run,
               'sources': {'baselineLinux': {'readAt': None, 'status': 'pending', 'reason': 'planted', 'pendingSha': None}},
               'rows': list(rows)}
        if full == 'fresh':
            full = {'checkedTo': checked_to, 'at': iso(), 'run': None}
        if full is not None:
            doc['full'] = full
        return doc

    def state_commit(self, doc):
        return _git_fixture.commit_tree(self.repo, {'main_check.json': json.dumps(doc, indent=1) + '\n'}, 'planted state')

    def seed_state(self, checked_to, rows=(), run=None, full='fresh', extra=None):
        """The state branch of the remote reset to a root commit holding the state document (and any `extra` files a
        peer workflow keeps on that branch): one `fast-import`."""
        text = json.dumps(self.state_doc(checked_to, rows, run, full), indent=1) + '\n'
        _git_fixture.history(self.remote, ({'main_check.json': text, **(extra or {})}, 'planted state', 0),
                             ref='refs/heads/main-check-state', root=True, force=True)

    def remote_ref(self, branch):
        result = subprocess.run(['git', '--git-dir', str(self.remote), 'rev-parse', '-q', '--verify', 'refs/heads/' + branch],
                                capture_output=True, text=True)
        return result.stdout.strip() or None

    def remote_state(self):
        text = subprocess.run(['git', '--git-dir', str(self.remote), 'show', 'main-check-state:main_check.json'],
                              capture_output=True, text=True, check=True).stdout
        return json.loads(text)

    def row(self, name, kind='proof', commit=None, session=None, cleared_at=None, cleared_by=None, platform=PLATFORM,
            first_line='FAIL: planted', cause=None):
        return {'name': name, 'kind': kind, 'platform': platform, 'commit': commit, 'session': session,
                'firstLine': first_line, 'firstSeen': iso(3600), 'clearedAt': cleared_at, 'clearedBy': cleared_by,
                'cause': cause}

    def open_rows(self, platform=PLATFORM):
        return [r for r in self.remote_state()['rows'] if r['clearedAt'] is None and r['platform'] == platform]

    def plan_close(self, record='green', **plan):
        """Plant the close's outcome: `record` names the proofs that ran (`proofs`), the files with a failing case (`red`,
        each with its text) and the quarantined entries that failed; None plants a run with no junit file."""
        if record == 'green':
            record = {}
        self.write('.claude/scratch/close_plan.json', json.dumps(dict(plan, record=record)))

    def red_record(self, *reds, proofs=None):
        return {'red': list(reds), 'proofs': proofs or [r['proof'] for r in reds]}

    def red(self, proof, detail='FAIL: unit regressed\n'):
        return {'proof': proof, 'detail': detail}

    def gate_step(self, kind, ident=None, tip=None, failed=None, exit=None, passed=None):
        """One gate invocation: the verdict's exit code, the `FAILED_TEST=` lines a FAIL names and the `PASSED_TEST=` lines
        of the tests it saw pass (a gate that keeps no pass list prints none)."""
        if kind == 'IMPORT_FAIL':
            kind, failed = 'FAIL', []
        if failed is None and kind == 'FAIL':
            failed = ['Planted.Tests.Default_Fails']
        lines = (['STAGE planted gate'] + ['FAILED_TEST=' + i for i in failed or []]
                 + ['PASSED_TEST=' + i for i in passed or []] + ['VERDICT=' + kind])
        return {'stdout': '\n'.join(lines) + '\n', 'exit': EXIT_CODES[kind] if exit is None else exit}

    def plan_gate(self, *steps):
        self.write('.claude/scratch/gate_plan.json', json.dumps(list(steps)))

    def gate_calls(self):
        """The flags of each call the planted gate script got, as the stub's own calls file lists them."""
        return [','.join(run['flags']) for run in self.gate_runs if run['script'] == 'planted_gate']

    def run_child(self, cmd, *, cwd, env, log_path, echo, cap_seconds, **options):
        """`main_check.run_logged` for a stage's child: a planted plan answers unless the case names the child `live`."""
        kind = 'close' if echo is main_check.CLOSE_ECHO else 'gate'
        self.caps.append((kind, cap_seconds, options))
        if kind == 'close':
            self.__dict__.setdefault('close_cmds', []).append(list(cmd))
        if kind in self.live:
            return REAL_RUN_LOGGED(cmd, cwd=cwd, env=env, log_path=log_path, echo=echo, cap_seconds=cap_seconds, **options)
        scratch = Path(cwd) / '.claude' / 'scratch'
        if kind == 'close':
            plan = json.loads((scratch / 'close_plan.json').read_text(encoding='utf-8'))
            junit = next(arg.split('=', 1)[1] for arg in cmd if arg.startswith('--junitxml='))
            if plan.get('record') is not None:
                write_junit(plan['record'], junit)
            elif os.path.exists(junit):
                os.remove(junit)
            text, code = ''.join(line + '\n' for line in plan.get('lines', [])), plan.get('exit', 0)
        else:
            script = next(arg for arg in cmd if arg.endswith('.ps1'))
            name = Path(script).stem
            plan = json.loads((scratch / 'gate_plan.json').read_text(encoding='utf-8'))
            step = plan[min(sum(run['script'] == name for run in self.gate_runs), len(plan) - 1)]
            self.gate_runs.append({'script': name, 'cmd': list(cmd),
                                   'flags': sorted(arg[1:] for arg in cmd[cmd.index(script) + 1:] if arg.startswith('-'))})
            text, code = step['stdout'], None if step['exit'] is None else int(step['exit'])
        Path(log_path).parent.mkdir(parents=True, exist_ok=True)
        Path(log_path).write_text(text, encoding='utf-8')
        for line in text.splitlines():
            if echo.match(line):
                print('  ' + line, flush=True)
        return code, text

    def run_dir(self, run_id):
        return self.repo / '.claude' / 'scratch' / 'main_check' / run_id

    def record(self, run_id, name):
        path = self.run_dir(run_id) / (name + '.json')
        if not path.exists():
            self.fail('no %s record for run %s; stage output:\n%s' % (name, run_id, self.last_out))
        return json.loads(path.read_text(encoding='utf-8'))

    last_out = ''

    def mc(self, *args, env=None):
        """The CLI's exit code and output, from `main_check.main` in this process under `env`."""
        with patch.dict(os.environ, env or {}):
            code, out, err = run_hook(main_check, list(args), '')
        return code, out + err

    def spawn(self, *args, env=None):
        """The same call as its own process: the CLI path, the console encoding and the planted `pwsh` gate are real."""
        result = subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True, text=True,
                                env=dict(os.environ, **(env or {})), cwd=str(self.repo), encoding='utf-8',
                                errors='replace')
        return result.returncode, result.stdout + result.stderr

    def stage(self, name, run_id='run1', *extra, env=None, run=None):
        return (run or self.mc)(name, '--repo', str(self.repo), '--run-id', run_id, *extra, env=env)

    def whole_run(self, run_id='run1', *extra, stages=('close', 'gate', 'finalize')):
        """The stages in order (a case deciding on the gate stage's own record stops before finalize)."""
        outs = [self.stage(name, run_id, *(extra if name == 'close' else ())) for name in stages]
        self.last_out = '\n'.join(o[1] for o in outs)
        return outs[-1][0], self.last_out

    def ran(self):
        """The targets of the close's pytest pass: its targets file's lines, or the folder it names."""
        *_, option, folder = self.close_cmds[0]
        flag, _, listing = option.partition('=')
        return Path(listing).read_text(encoding='utf-8').splitlines() if flag == '--harness-targets' else [folder]

    def plant_start(self, run_id='r1', dispatched=False):
        """The `start` record the close stage leaves for a range from the state's `checkedTo` to HEAD."""
        began, tip = time.time(), self.head()
        main_check.put_record(str(self.repo), run_id, 'start', {
            'tip': tip, 'rangeStart': self.remote_state()['checkedTo'], 'dispatched': dispatched, 'startedAt': began,
            'liveUntil': began + JOB_MINUTES * 60})
        return tip

    def plant_close(self, run_id='r1', record='green', code=0, lines=(), quarantine=None):
        """The `close` record of a pytest pass that ended `code` and printed `lines`, from the junit file `record`
        describes (None: the pass left no junit file) through the close stage's own `close_doc`."""
        repo, start = str(self.repo), main_check.record(str(self.repo), run_id, 'start')
        junit = self.run_dir(run_id) / 'close_parallel.xml'
        if record is not None:
            write_junit({} if record == 'green' else record, junit)
        began = time.time()
        doc = main_check.close_doc(code, ''.join(line + '\n' for line in lines), [str(junit)], start['tip'],
                                   start['rangeStart'], quarantine or {}, began, began + 1)
        main_check.put_record(repo, run_id, 'close', doc)


class StageCase(MainCheckCase):
    """A planted case: a local repository with no remote. The gate and finalize stages run as their functions in this
    process and the close through the CLI in this process; the state a stage reads and would push is `self.state`, and
    the commits `land` makes move `origin/main` locally."""

    def setUp(self):
        RepoCase.setUp(self)
        self.aux = tempfile.TemporaryDirectory(prefix='main_check_aux_')
        self.addCleanup(self.aux.cleanup)
        self.plant_seams()
        patch.object(main_check, 'remote_git', self.remote_git).start()
        patch.object(main_check, 'load_state', self.load_state).start()
        patch.object(main_check, 'update_state', self.update_state).start()
        self.gate_runs, self.caps = [], []
        self.tips = [self.base]
        self.state = self.state_doc(self.base)
        self.origin_main = self.base

    def load_state(self, repo, with_main=False):
        """`main_check.load_state` over the planted state: (a state sha, a copy of the state, `origin/main`'s sha)."""
        return 'planted-state', copy.deepcopy(self.state), self.origin_main if with_main else None

    def update_state(self, repo, mutate, held=None):
        self.state = mutate(copy.deepcopy(self.state))
        return self.state

    def seed_state(self, checked_to, rows=(), run=None, full='fresh'):
        self.state = self.state_doc(checked_to, rows, run, full)

    def remote_state(self):
        return self.state

    def push(self):
        sha = self.origin_main = self.head()
        self.move_ref(self.repo / '.git', main_check.ORIGIN_MAIN, sha)
        return sha

    def redeclare(self, **kwargs):
        self.declare_gate(**kwargs)
        self.commit_as('declare the gate')
        self.seed_state(self.head())

    def publish_state(self, doc=None):
        """The local ref a clone holds after fetching the state branch, from the planted state (`--rows` and `--status`
        read only this ref)."""
        self.move_ref(self.repo / '.git', main_check.STATE_REF, self.state_commit(doc or self.state))

    def call(self, function, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = function(*args)
        return code, out.getvalue() + err.getvalue()

    def stage(self, name, run_id='r1', *extra, cap=main_check.DEFAULT_CAP_MINUTES):
        repo = str(self.repo)
        if name == 'gate':
            return self.call(main_check.run_gate, repo, run_id, cap)
        if name == 'close':
            return self.mc('close', '--repo', repo, '--run-id', run_id, *extra)
        return self.call(main_check.run_finalize, repo, run_id)

    def run_planted(self, run_id='r1', record='green', stages=('gate', 'finalize'), dispatched=False, **close):
        """The range from the state's `checkedTo` to HEAD, closed by a planted pass (`plant_close`), then each stage."""
        self.plant_start(run_id, dispatched)
        self.plant_close(run_id, record, **close)
        outs = [self.stage(name, run_id) for name in stages]
        self.last_out = '\n'.join(o[1] for o in outs)
        return outs[-1][0], self.last_out

    def project_range(self, session='sess-p'):
        self.land('harness edit', session='sess-h', **{'.claude__notes.md': 'a%d\n' % len(self.tips)})
        return self.land('project edit', session=session, **{'project.godot': 'config%d\n' % len(self.tips)})

    def gate_rows(self):
        return [r for r in self.state['rows'] if r['kind'] == 'gate']


class Verdict(StageCase):
    """What finalize decides from a run's records: whether `checkedTo` moves, the outcome, and the rows it opens."""

    def test_checked_to_moves_on_green_and_on_red_with_nothing_unrun_and_the_wall_names_each_stage(self):
        sha = self.land('first', **{'.claude__notes.md': 'a\n'})
        rc, out = self.run_planted('r1')
        self.assertEqual((self.state['checkedTo'], self.state['run']['outcome']), (sha, 'green'), out)
        self.assertEqual(sorted(self.state['run']['wall']), ['close', 'finalize', 'gate'])
        self.assertTrue(all(v is None or v >= 0 for v in self.state['run']['wall'].values()))
        sha = self.land('second', **{'.claude__notes.md': 'b\n'})
        rc, out = self.run_planted('r2', self.red_record(self.red('test_unit.py')))
        self.assertEqual((self.state['checkedTo'], self.state['run']['outcome']), (sha, 'red'), out)

    def test_a_red_row_names_every_session_that_landed_in_the_range(self):
        # The close runs no bisect, so a red belongs to each session whose commits its range holds.
        self.land('first', session='sess-a', **{'.claude__notes.md': 'a\n'})
        self.land('second', session='sess-a', **{'.claude__notes.md': 'b\n'})
        self.run_planted('r1', self.red_record(self.red('test_unit.py')))
        rows = [r for r in self.state['rows'] if r['name'] == 'test_unit.py']
        self.assertEqual([(r['commit'], r['session']) for r in rows], [(None, 'sess-a')])
        self.land('third', session='sess-b', **{'.claude__notes.md': 'c\n'})
        self.land('fourth', session='sess-c', **{'.claude__notes.md': 'd\n'})
        self.run_planted('r2', self.red_record(self.red('test_other.py')))
        rows = [r for r in self.state['rows'] if r['name'] == 'test_other.py']
        self.assertEqual([(r['commit'], r['session']) for r in rows], [(None, 'sess-b sess-c')])
        # A commit with no trailer (a cherry-picked delegate commit) claims no session.
        self.land('fifth', session='sess-d', **{'.claude__notes.md': 'e\n'})
        self.land('sixth', **{'.claude__notes.md': 'f\n'})
        self.run_planted('r3', self.red_record(self.red('test_third.py')))
        rows = [r for r in self.state['rows'] if r['name'] == 'test_third.py']
        self.assertEqual([(r['commit'], r['session']) for r in rows], [(None, 'sess-d')])

    def test_a_case_that_outran_its_bound_gets_the_timeout_cause_and_a_crashed_worker_the_crash_cause(self):
        self.land('first', **{'.claude__tests__test_slow_unit.py': 'print("ok")\n',
                              '.claude__tests__test_dead_unit.py': 'print("ok")\n',
                              '.claude__tests__test_unit.py': 'print("ok")\n'})
        rc, out = self.run_planted('r1', self.red_record(
            self.red('test_slow_unit.py', 'test_slow_unit.py: fail\nTIMEOUT after 120s\n'),
            self.red('test_dead_unit.py', "worker 'gw3' crashed while running '.claude/tests/test_dead_unit.py::proof'"),
            self.red('test_unit.py')))
        rows = {r['name']: r for r in self.open_rows()}
        self.assertEqual({n: (r['cause'], r['commit']) for n, r in rows.items()},
                         {'test_slow_unit.py': ('timeout', None), 'test_dead_unit.py': ('crash', None),
                          'test_unit.py': (None, None)}, out)
        self.assertEqual(self.state['checkedTo'], self.tips[-1], out)


    def test_a_close_with_no_record_is_no_verdict_and_leaves_checked_to(self):
        # Each way a close ends without a record: a pytest that crashed (its cause line), one the cap killed, and a
        # close that raised after its start write and left no close record at all.
        for label, close in (('crashed', dict(record=None, code=3, lines=['pytest: internal error: planted'])),
                             ('killed', dict(record=None, code=None)), ('raised', None), ('errored', 'error')):
            with self.variant(label):
                self.land('first %s' % label, **{'.claude__notes.md': label + '\n'})
                before = self.state['checkedTo']
                self.plant_start(label)
                if close == 'error':  # the record a close writes when its checkout or submodule update failed
                    main_check.put_record(str(self.repo), label, 'close', {
                        'error': 'submodule: git submodule update failed: planted', 'startedAt': 0, 'endedAt': 0, 'wall': 0})
                elif close:
                    self.plant_close(label, **close)
                rc, out = self.stage('finalize', label)
                self.assertEqual((self.state['checkedTo'], self.state['run']['outcome']), (before, 'no-verdict'), out)
                self.assertIn({'crashed': 'internal error: planted', 'killed': 'killed by its cap',
                               'raised': 'no record of this run', 'errored': 'submodule: git submodule'}[label],
                              self.state['run']['detail'], out)
                self.assertIsNotNone(self.state['run']['end'], out)
                self.assertNotEqual(rc, 0, out)

    def test_finalize_takes_only_its_own_runs_close_and_gate_records(self):
        self.land('project edit', **{'project.godot': 'config\n'})
        self.plan_gate(self.gate_step('PASS', '20261118-000003-3'))
        self.plant_start('prior')
        self.plant_close('prior')
        self.stage('gate', 'prior')
        self.plant_start('new')
        self.plant_close('new')
        rc, out = self.stage('finalize', 'new')
        self.assertEqual(self.state['checkedTo'], self.base, 'a green gate record at the same tip from an earlier run never stands in: ' + out)
        self.assertEqual(self.state['run']['outcome'], 'no-verdict', out)
        self.assertIn('gate', self.state['run']['detail'], out)
        self.plant_start('again')
        self.plant_close('again')
        self.stage('gate', 'again')
        (self.run_dir('again') / 'close.json').unlink()
        rc, out = self.stage('finalize', 'again')
        self.assertEqual(self.state['checkedTo'], self.base, 'a green close record from an earlier run never stands in: ' + out)
        self.assertIn('close', self.state['run']['detail'], out)

    def test_a_gate_fail_writes_a_row_per_failed_test_with_the_ranges_one_non_harness_commit_and_never_reruns(self):
        culprit = self.project_range()
        ids = ['Planted.Tests.Integration.First.FirstTests.First_Fails',
               'Planted.Tests.Logic.Other.SecondTests.Second_Fails']
        self.plan_gate(self.gate_step('FAIL', '20261118-000010-10', failed=ids + [ids[0].rsplit('.', 1)[1]]),
                       self.gate_step('PASS', '20261118-000011-11'))
        rc, out = self.run_planted('r1')
        self.assertEqual(len(self.gate_calls()), 1, 'a FAIL is never rerun: ' + out)
        self.assertEqual(sorted(r['name'] for r in self.gate_rows()), sorted(ids), out)
        self.assertEqual({(r['commit'], r['session'], r['platform']) for r in self.gate_rows()}, {(culprit, 'sess-p', PLATFORM)})
        self.assertEqual((self.state['checkedTo'], self.state['run']['outcome']), (culprit, 'red'), out)

    def test_a_gate_fail_no_one_commit_owns_names_every_session_the_range_holds(self):
        # With two commits that owe the gate, none is the culprit: a row naming nobody let the land read as green.
        self.project_range()
        self.project_range(session='sess-q')
        self.plan_gate(self.gate_step('FAIL', failed=['Planted.Tests.Logic.Math.Add_Fails']))
        rc, out = self.run_planted('r1')
        self.assertEqual([(r['commit'], r['session']) for r in self.gate_rows()], [(None, 'sess-h sess-p sess-q')], out)

    def test_two_failed_test_lines_one_a_bare_duplicate_write_one_row_for_the_full_id(self):
        culprit = self.project_range()
        full = 'Planted.Tests.Logic.Math.Add_Fails'
        self.plan_gate(self.gate_step('FAIL', failed=[full, 'Add_Fails']))
        self.run_planted('r1')
        self.assertEqual([(r['name'], r['commit']) for r in self.gate_rows()], [(full, culprit)])

    def test_a_later_full_pass_clears_every_gate_row_and_only_those(self):
        self.project_range()
        self.land('a proof the row names', **{'.claude__tests__test_x.py': 'print("ok")\n'})
        self.seed_state(self.base, rows=[self.row('A.B.One', kind='gate'), self.row('A.B.Two', kind='gate'),
                                          self.row('test_x.py', kind='proof')])
        self.plan_gate(self.gate_step('PASS', '20261118-000012-12'))
        rc, out = self.run_planted('r1', {'proofs': []})
        rows = {r['name']: r for r in self.state['rows']}
        for name in ('A.B.One', 'A.B.Two'):
            self.assertTrue(rows[name]['clearedAt'] and rows[name]['clearedBy'] == self.tips[-1], out)
        self.assertIsNone(rows['test_x.py']['clearedAt'], 'a full gate PASS clears gate rows only: ' + out)

    def test_a_green_gate_that_ran_a_subset_clears_only_the_rows_its_pass_list_names(self):
        # A land's gate runs only the specs its range affects: its green says nothing about a row in a spec it never ran.
        self.project_range()
        self.seed_state(self.base, rows=[self.row('A.ran', kind='gate'), self.row('A.not_run', kind='gate'),
                                          self.row('test_x.py', kind='proof')])
        self.plan_gate(self.gate_step('PASS', passed=['typecheck', 'A.ran', 'A.unknown']))
        rc, out = self.run_planted('r1')
        rows = {r['name']: r for r in self.state['rows']}
        self.assertTrue(rows['A.ran']['clearedAt'] and rows['A.ran']['clearedBy'] == self.tips[-1], out)
        self.assertIsNone(rows['A.not_run']['clearedAt'], 'a test the green gate never ran stays open: ' + out)
        self.assertNotIn('A.unknown', rows, 'a pass for a test with no row opens none: ' + out)
        self.assertEqual((self.state['checkedTo'], self.state['run']['outcome']), (self.tips[-1], 'green'), out)

    def test_a_whole_suite_green_clears_every_row_it_ran(self):
        self.project_range()
        names = ['A.One', 'A.Two', 'A.Three']
        self.seed_state(self.base, rows=[self.row(n, kind='gate') for n in names])
        self.plan_gate(self.gate_step('PASS', passed=['typecheck', 'vitest'] + names))
        rc, out = self.run_planted('r1')
        self.assertEqual({r['name'] for r in self.state['rows'] if r['clearedAt']}, set(names), out)

    def spec_row(self, line, title='a Not now reason is said', spec='urgent.spec.ts', project='desktop'):
        return self.row('[%s] \u203a %s:%d:1 \u203a %s' % (project, spec, line, title), kind='gate')

    def spec_ids(self, *lines, title='a Not now reason is said', spec='urgent.spec.ts', project='desktop'):
        return ['[%s] \u203a %s:%d:1 \u203a %s' % (project, spec, n, title) for n in lines]

    def row_by_name(self, name):
        return next(r for r in self.state['rows'] if r['name'] == name)

    def land_specs(self, *specs):
        self.land('specs', **{'e2e__' + spec: 'test\n' for spec in specs})

    def test_a_gate_row_clears_when_a_green_gate_ran_its_spec_and_no_test_has_its_id(self):
        # A Playwright id carries the test's line, so a moved, renamed, split or deleted test never appears by its old id again.
        self.land_specs('urgent.spec.ts', 'other.spec.ts')
        self.project_range()
        old = self.spec_row(369)
        cases = {'moved': self.spec_ids(371),
                 'renamed': self.spec_ids(369, title='a refused reason is said'),
                 'split into four': [i for n in range(4) for i in self.spec_ids(369 + n * 10, title='scenario %d' % n)],
                 'deleted': self.spec_ids(41, title='the strip does not flicker')}
        for label, passed in cases.items():
            with self.variant(label):
                self.seed_state(self.base, rows=[old])
                self.plan_gate(self.gate_step('PASS', passed=['typecheck'] + passed))
                rc, out = self.run_planted('r-' + label.replace(' ', '-'))
                row = self.row_by_name(old['name'])
                self.assertTrue(row['clearedAt'] and row['clearedBy'] == self.tips[-1], label + ': ' + out)

    def test_a_gate_row_stays_open_while_a_green_gate_never_ran_its_spec_or_its_project(self):
        self.land_specs('urgent.spec.ts', 'other.spec.ts')
        self.project_range()
        rows = [self.spec_row(10, spec='other.spec.ts'), self.spec_row(369, project='phone')]
        self.seed_state(self.base, rows=rows)
        self.plan_gate(self.gate_step('PASS', passed=['typecheck'] + self.spec_ids(41)))
        rc, out = self.run_planted('r1')
        for row in rows:
            self.assertIsNone(self.row_by_name(row['name'])['clearedAt'], 'a spec or project the gate never ran proves nothing: ' + out)

    def test_a_gate_row_clears_once_its_spec_file_is_no_longer_tracked_and_not_before(self):
        self.land_specs('urgent.spec.ts', 'gone.spec.ts')
        row = self.spec_row(7, spec='gone.spec.ts')
        self.project_range()
        self.seed_state(self.base, rows=[row])
        self.plan_gate(self.gate_step('PASS', passed=['typecheck'] + self.spec_ids(41)))
        self.run_planted('r1')
        self.assertIsNone(self.row_by_name(row['name'])['clearedAt'], 'a tracked spec the gate never ran stays open')
        (self.repo / 'e2e' / 'gone.spec.ts').unlink()
        self.land('delete the spec')
        self.seed_state(self.state['checkedTo'], rows=[self.row_by_name(row['name'])])
        self.plan_gate(self.gate_step('PASS', passed=['typecheck'] + self.spec_ids(41)))
        rc, out = self.run_planted('r2')
        self.assertTrue(self.row_by_name(row['name'])['clearedAt'], 'a spec file removed from the tree clears its rows: ' + out)

    def test_a_vitest_gate_row_clears_when_a_green_gate_ran_its_file_without_that_test_name(self):
        self.land('files', **{'convex__x.test.ts': 'x\n', 'convex__y.test.ts': 'y\n'})
        self.project_range()
        rows = [self.row('convex/x.test.ts > old name', kind='gate'), self.row('convex/y.test.ts > never ran', kind='gate')]
        self.seed_state(self.base, rows=rows)
        self.plan_gate(self.gate_step('PASS', passed=['typecheck', 'convex/x.test.ts', 'convex/x.test.ts > new name']))
        rc, out = self.run_planted('r1')
        self.assertTrue(self.row_by_name(rows[0]['name'])['clearedAt'], out)
        self.assertIsNone(self.row_by_name(rows[1]['name'])['clearedAt'], out)

    def test_a_red_gate_never_clears_a_row_by_absence(self):
        # A red gate may have stopped early or skipped a serial group's tests: absence from its lists proves nothing.
        self.land_specs('urgent.spec.ts')
        self.project_range()
        old = self.spec_row(369)
        self.seed_state(self.base, rows=[old])
        moved_and_failing = self.spec_ids(371)
        self.plan_gate(self.gate_step('FAIL', failed=moved_and_failing, passed=['typecheck'] + self.spec_ids(41)))
        rc, out = self.run_planted('r1')
        self.assertIsNone(self.row_by_name(old['name'])['clearedAt'], out)
        self.assertEqual(self.row_by_name(moved_and_failing[0])['clearedAt'], None, 'the moved test failing opens its own row: ' + out)

    def test_gate_id_scope_reads_a_playwright_and_a_vitest_id_and_nothing_else(self):
        self.assertEqual(main_check.gate_id_scope('[desktop] \u203a urgent.spec.ts:369:1 \u203a a title \u203a deeper'),
                         ('[desktop] \u203a urgent.spec.ts', 'urgent.spec.ts'))
        self.assertEqual(main_check.gate_id_scope('convex/x.test.ts > some name > deeper'), ('convex/x.test.ts', 'convex/x.test.ts'))
        for bare in ('typecheck', 'vitest', 'e2e:unattributed', 'convex/x.test.ts', 'A.B.One', ''):
            self.assertIsNone(main_check.gate_id_scope(bare), bare)

    def test_a_tracked_spec_in_a_subfolder_is_not_gone_however_its_id_spells_the_folder(self):
        res = {'gate_pass': True, 'gate_scopes': set(), 'tracked': ['e2e/playtest/gdd-turn.spec.ts', 'e2e/urgent.spec.ts']}
        for spelled in ('playtest\\gdd-turn.spec.ts', 'playtest/gdd-turn.spec.ts'):
            self.assertFalse(main_check.gate_row_gone('[desktop] › %s:4:1 › a title' % spelled, res), spelled)
        self.assertTrue(main_check.gate_row_gone('[desktop] › playtest\\gone.spec.ts:4:1 › a title', res))

    def test_gate_passed_ids_by_exit(self):
        green = {'exit': 0, 'passedTests': ['A.one', 'A.two'], 'failedTests': []}
        self.assertEqual(main_check.gate_passed_ids(green, []), {'A.one', 'A.two'})
        self.assertEqual(main_check.gate_passed_ids(dict(green, passedTests=[]), []), set())
        red = {'exit': 1, 'passedTests': ['A.one', 'A.two'], 'failedTests': ['A.two']}
        self.assertEqual(main_check.gate_passed_ids(red, ['A.two']), {'A.one'})
        self.assertEqual(main_check.gate_passed_ids(dict(red, exit=2), ['A.two']), set())
        self.assertEqual(main_check.gate_passed_ids(dict(red, exit=None), ['A.two']), set())

    def test_a_red_gate_clears_the_open_gate_rows_its_own_pass_list_names_and_only_those(self):
        self.project_range()
        self.seed_state(self.base, rows=[self.row('A.passed', kind='gate'), self.row('A.failed', kind='gate'),
                                          self.row('A.skipped', kind='gate'), self.row('A.both', kind='gate')])
        self.plan_gate(self.gate_step('FAIL', failed=['A.failed', 'A.both'], passed=['A.passed', 'A.both', 'A.unknown']))
        rc, out = self.run_planted('r1')
        rows = {}
        for r in self.state['rows']:
            rows.setdefault(r['name'], []).append(r)
        self.assertTrue(rows['A.passed'][0]['clearedAt'] and rows['A.passed'][0]['clearedBy'] == self.tips[-1], out)
        for name in ('A.failed', 'A.skipped', 'A.both'):
            self.assertIsNone(rows[name][0]['clearedAt'], name + ' stays open: ' + out)
        self.assertNotIn('A.unknown', rows, 'a pass for a test with no row opens none: ' + out)
        self.assertEqual(self.state['run']['outcome'], 'red', out)

    def test_a_red_gate_that_prints_no_pass_list_clears_no_gate_row(self):
        self.project_range()
        self.seed_state(self.base, rows=[self.row('A.old', kind='gate')])
        self.plan_gate(self.gate_step('FAIL', failed=['A.failed']))
        rc, out = self.run_planted('r1')
        old = next(r for r in self.state['rows'] if r['name'] == 'A.old')
        self.assertIsNone(old['clearedAt'], out)

    def test_a_pass_list_without_a_gate_verdict_clears_nothing(self):
        self.project_range()
        for kind in ('FAIL', 'WARN'):
            with self.variant(kind):
                self.seed_state(self.base, rows=[self.row('A.old', kind='gate')])
                self.plan_gate(self.gate_step(kind, failed=[] if kind == 'FAIL' else None, passed=['A.old']))
                rc, out = self.run_planted('r-' + kind)
                old = next(r for r in self.state['rows'] if r['name'] == 'A.old')
                self.assertIsNone(old['clearedAt'], 'a gate that names no verdict proves no row: ' + out)

    def test_each_no_verdict_gate_outcome_leaves_checked_to_writes_no_row_and_records_the_outcome(self):
        self.project_range()
        for verdict in ('WARN', 'INVALID', 'INCOMPLETE', 'BLOCKED', 'BUSY', 'CONTENTION', 'HANG', 'IMPORT_FAIL'):
            with self.variant(verdict):
                self.seed_state(self.base)
                self.gate_runs.clear()
                self.plan_gate(self.gate_step(verdict), self.gate_step(verdict))
                rc, out = self.run_planted('r-' + verdict)
                self.assertEqual(self.state['checkedTo'], self.base, out)
                self.assertEqual(self.state['rows'], [], out)
                self.assertEqual(self.state['run']['outcome'], 'no-verdict', out)
                self.assertIn('gate', self.state['run']['detail'], out)
                self.assertNotEqual(rc, 0, 'a run with no verdict ends its job red: ' + out)

    def test_an_exit_never_listed_for_retry_runs_once_and_is_no_verdict(self):
        self.redeclare(retry_exits=None)
        self.project_range()
        self.plan_gate(self.gate_step('CONTENTION'), self.gate_step('PASS'))
        rc, out = self.run_planted('r1')
        self.assertEqual(len(self.gate_calls()), 1, out)
        self.assertEqual((self.state['run']['outcome'], self.state['checkedTo']), ('no-verdict', self.git('rev-parse', 'HEAD~2')), out)

    def test_finalize_judges_the_gate_on_the_gate_stages_own_owed_verdict(self):
        # After the gate ran, the checkout's declaration lists the range's one project path as a gate output: a
        # finalize that re-derived `owed` would call the gate unowed and drop its FAIL.
        self.project_range()
        self.plan_gate(self.gate_step('FAIL', failed=['Planted.Tests.Owed_Fails']))
        self.plant_start('r1')
        self.plant_close('r1')
        self.stage('gate', 'r1')
        self.declare_gate(outputs=GATE_OUTPUTS + ['project.godot'])
        rc, out = self.stage('finalize', 'r1')
        self.assertEqual([r['name'] for r in self.gate_rows()], ['Planted.Tests.Owed_Fails'], out)
        self.assertEqual(self.state['run']['outcome'], 'red', out)

    def test_a_fail_exit_naming_no_test_is_no_verdict_and_checked_to_stays(self):
        self.project_range()
        self.plan_gate(self.gate_step('FAIL', failed=[]))
        rc, out = self.run_planted('r1')
        self.assertEqual((self.state['checkedTo'], self.state['rows'], self.state['run']['outcome']), (self.base, [], 'no-verdict'), out)

    def test_a_pass_exit_stands_with_no_ledger_file_in_the_tree(self):
        tip = self.project_range()
        self.plan_gate(self.gate_step('PASS'))
        rc, out = self.run_planted('r1')
        self.assertFalse((self.repo / '.claude' / 'scratch' / 'gate_ledger').exists())
        self.assertEqual((self.state['checkedTo'], self.state['run']['outcome']), (tip, 'green'), out)

    def test_a_malformed_declaration_is_no_verdict_not_a_silent_skip(self):
        self.write(ADAPTATION, json.dumps({'gate_cadence': {'main': {'command': 'run it'}}}))
        self.commit_as('malformed declaration')
        start = self.head()
        self.seed_state(start)
        self.project_range()
        rc, out = self.run_planted('r1')
        self.assertEqual((self.state['checkedTo'], self.state['run']['outcome']), (start, 'no-verdict'), out)
        self.assertEqual(self.gate_calls(), [], out)

    def test_failed_test_ids_collapse_a_bare_name_into_the_full_id_that_ends_with_it(self):
        self.assertEqual(main_check.failed_test_ids(['A.B.Add_Fails', 'Add_Fails', 'C.D.Other', 'A.B.Add_Fails']),
                         ['A.B.Add_Fails', 'C.D.Other'])
        self.assertEqual(main_check.failed_test_ids(None), [])


class Rows(StageCase):
    def test_a_proof_row_clears_on_a_recorded_pass_and_keeps_clearedAt_and_clearedBy(self):
        self.land('first', **{'.claude__notes.md': 'a\n', '.claude__tests__test_unit.py': 'print("ok")\n'})
        self.seed_state(self.base, rows=[self.row('test_unit.py', commit='abc')])
        self.run_planted('r1', {'proofs': ['test_unit.py']})
        row = [r for r in self.state['rows'] if r['name'] == 'test_unit.py'][0]
        self.assertTrue(row['clearedAt'])
        self.assertEqual(row['clearedBy'], self.tips[-1])
        self.assertEqual(row['commit'], 'abc')

    def test_a_proof_that_ran_no_case_stays_open(self):
        self.land('first', **{'.claude__notes.md': 'a\n', '.claude__tests__test_unit.py': 'print("ok")\n'})
        self.seed_state(self.base, rows=[self.row('test_unit.py')])
        self.run_planted('r1', {'proofs': []})
        self.assertEqual([r['name'] for r in self.open_rows()], ['test_unit.py'])

    def test_a_deleted_proofs_row_clears_with_the_deleting_tip(self):
        self.seed_state(self.base, rows=[self.row('test_gone.py')])
        sha = self.land('nothing of that proof exists', **{'.claude__notes.md': 'a\n'})
        self.run_planted('r1')
        row = self.state['rows'][0]
        self.assertEqual((row['name'], row['clearedBy']), ('test_gone.py', sha))
        self.assertTrue(row['clearedAt'])

    def test_a_recorded_pass_clears_a_timeout_row_and_a_red_keeps_its_row(self):
        self.land('first', **{'.claude__tests__test_unit.py': 'print("ok")\n',
                              '.claude__tests__test_still.py': 'print("ok")\n'})
        self.seed_state(self.base, rows=[self.row('test_unit.py', cause='timeout', first_line='TIMEOUT after 900s'),
                                          self.row('test_still.py')])
        rc, out = self.run_planted('r1', {'proofs': ['test_unit.py', 'test_still.py'],
                                          'red': [self.red('test_still.py', 'FAIL: planted\n')]})
        rows = {r['name']: r for r in self.state['rows']}
        self.assertTrue(rows['test_unit.py']['clearedAt'], 'a recorded pass clears a timeout row: ' + out)
        self.assertIsNone(rows['test_still.py']['clearedAt'], out)

    def test_a_later_red_on_a_proof_with_an_open_row_keeps_a_row_open_with_its_new_line(self):
        self.land('first', **{'.claude__tests__test_unit.py': 'print("ok")\n'})
        self.seed_state(self.base, rows=[self.row('test_unit.py', cause='timeout', first_line='TIMEOUT after 900s')])
        rc, out = self.run_planted('r1', {'proofs': ['test_unit.py'],
                                          'red': [self.red('test_unit.py', 'AssertionError: a new break\n')]})
        lines = sorted(r['firstLine'] for r in self.open_rows() if r['name'] == 'test_unit.py')
        self.assertEqual(lines, ['AssertionError: a new break', 'TIMEOUT after 900s'], out)

    def test_a_timeout_with_output_opens_no_second_row_beside_an_open_timeout_row(self):
        self.land('first', **{'.claude__tests__test_unit.py': 'print("ok")\n'})
        self.seed_state(self.base, rows=[self.row('test_unit.py', cause='timeout', first_line='TIMEOUT after 900s')])
        rc, out = self.run_planted('r1', {'proofs': ['test_unit.py'], 'red': [
            self.red('test_unit.py', 'TIMEOUT after 120s\nFAIL: planted partial output\n')]})
        self.assertEqual([r['firstLine'] for r in self.open_rows() if r['name'] == 'test_unit.py'],
                         ['TIMEOUT after 900s'], out)

    def test_a_timeout_row_names_the_timeout_whatever_the_proof_printed_before_it_was_ended(self):
        self.land('first', **{'.claude__tests__test_unit.py': 'print("ok")\n'})
        rc, out = self.run_planted('r1', {'proofs': ['test_unit.py'], 'red': [
            self.red('test_unit.py', 'TIMEOUT after 120s\nFAIL: planted partial output\n')]})
        self.assertEqual([(r['cause'], r['firstLine']) for r in self.open_rows() if r['name'] == 'test_unit.py'],
                         [('timeout', 'TIMEOUT after 120s')], out)
        rc, out = self.run_planted('r2', {'proofs': ['test_unit.py'],
                                          'red': [self.red('test_unit.py', 'FAIL: planted partial output\n')]})
        self.assertEqual(sorted(((r['cause'], r['firstLine']) for r in self.open_rows() if r['name'] == 'test_unit.py'), key=str),
                         [('timeout', 'TIMEOUT after 120s'), (None, 'FAIL: planted partial output')],
                         'an assertion red is its own row, never absorbed by the timeout row: ' + out)

    def test_a_run_clears_only_its_own_platforms_rows(self):
        self.land('first', **{'.claude__tests__test_unit.py': 'print("ok")\n'})
        self.seed_state(self.base, rows=[self.row('test_unit.py', platform='linux' if PLATFORM != 'linux' else 'windows')])
        self.run_planted('r1', {'proofs': ['test_unit.py']})
        self.assertTrue(all(r['clearedAt'] is None for r in self.state['rows']))

    def test_a_cleared_row_stays_thirty_days_and_then_goes(self):
        recent = self.row('test_recent.py', cleared_at=iso(10 * 86400), cleared_by='x')
        stale = self.row('test_stale.py', cleared_at=iso(31 * 86400), cleared_by='x')
        self.seed_state(self.base, rows=[recent, stale])
        self.land('first', **{'.claude__notes.md': 'a\n'})
        self.run_planted('r1')
        self.assertEqual([r['name'] for r in self.state['rows']], ['test_recent.py'])

    def test_rows_groups_a_timeout_row_apart_from_an_unclassified_row(self):
        self.seed_state(self.base, rows=[self.row('test_a.py', cause='timeout', first_line='TIMEOUT after 900s'),
                                          self.row('test_b.py')])
        self.publish_state()
        rc, out = self.call(main_check.print_rows, str(self.repo), None)
        self.assertEqual(rc, 0, out)
        self.assertLess(out.index('cause=timeout'), out.index('test_a.py'), out)
        self.assertLess(out.index('test_a.py'), out.index('cause=unclassified'), out)
        self.assertLess(out.index('cause=unclassified'), out.index('test_b.py'), out)

    def test_rows_prints_open_rows_and_session_filters_them(self):
        self.seed_state(self.base, rows=[self.row('test_a.py', session='s1'), self.row('test_b.py', session='s2'),
                                          self.row('test_c.py', session='s1', cleared_at=iso(60), cleared_by='y')])
        self.publish_state()
        rc, out = self.call(main_check.print_rows, str(self.repo), None)
        self.assertEqual(rc, 0, out)
        self.assertEqual([n for n in ('test_a.py', 'test_b.py', 'test_c.py') if n in out], ['test_a.py', 'test_b.py'])
        rc, out = self.call(main_check.print_rows, str(self.repo), 's1')
        self.assertEqual([n for n in ('test_a.py', 'test_b.py', 'test_c.py') if n in out], ['test_a.py'])

    def test_rows_heads_open_rows_with_the_runner_rerun_and_no_open_row_prints_none(self):
        self.seed_state(self.base, rows=[self.row('test_a.py', session='s1'),
                                          self.row('test_c.py', session='s2', cleared_at=iso(60), cleared_by='y')])
        self.publish_state()
        rc, out = self.call(main_check.print_rows, str(self.repo), None)
        self.assertEqual(rc, 0, out)
        self.assertLess(out.index('harness_tests.py --proofs-for'), out.index('test_a.py'), out)
        rc, out = self.call(main_check.print_rows, str(self.repo), 's2')
        self.assertEqual(rc, 0, out)
        self.assertNotIn('--proofs-for', out)

    def test_rows_gives_a_linux_row_the_lane_step_off_linux_and_the_rerun_on_linux(self):
        self.seed_state(self.base, rows=[self.row('test_lane.py', platform='linux')])
        self.publish_state()
        real = main_check.platform_name
        try:
            main_check.platform_name = lambda: 'windows'
            _rc, off_linux = self.call(main_check.print_rows, str(self.repo), None)
            main_check.platform_name = lambda: 'linux'
            _rc, on_linux = self.call(main_check.print_rows, str(self.repo), None)
        finally:
            main_check.platform_name = real
        self.assertIn(main_check.LINUX_NEXT, off_linux)
        self.assertNotIn(main_check.RED_NEXT, off_linux)
        self.assertIn(main_check.RED_NEXT, on_linux)
        self.assertNotIn(main_check.LINUX_NEXT, on_linux)

    def test_rows_with_no_state_ref_fails_without_printing_a_row(self):
        rc, out = self.call(main_check.print_rows, str(self.repo), None)
        self.assertNotEqual(rc, 0, out)
        self.assertIn('main-check-state', out)
        self.assertNotIn('test_', out)


class GateRuns(StageCase):
    """The gate stage: whether the range owes it, what it runs, how its exit maps to attempts and a record."""

    def test_a_range_changing_only_the_gates_declared_outputs_owes_no_gate(self):
        self.land('gate outputs', **{'out__baseline.json': '{}\n', 'out__durations.json': '{}\n'})
        self.plan_gate(self.gate_step('PASS', '20261118-000001-1'))
        rc, out = self.run_planted('r1')
        self.assertEqual(self.gate_calls(), [], out)
        self.assertEqual(self.state['run']['outcome'], 'green', out)

    def test_a_dispatched_run_owes_the_gate_on_an_unchanged_tree_and_runs_it_with_the_declared_flags(self):
        self.plan_gate(self.gate_step('PASS', '20261118-000002-2', tip=self.base))
        rc, out = self.run_planted('r1', dispatched=True)
        self.assertEqual(self.gate_calls(), ['NoBaselineUpdate,RetryOnly'], out)
        self.assertEqual(self.state['run']['outcome'], 'green', out)

    def test_contention_hang_and_busy_take_the_gates_next_step_before_they_are_recorded(self):
        self.project_range()
        self.plant_start('r1')
        self.plant_close('r1')
        for verdict in ('CONTENTION', 'HANG', 'BUSY'):
            with self.variant(verdict):
                self.gate_runs.clear()
                self.plan_gate(self.gate_step(verdict), self.gate_step('PASS'))
                rc, out = self.stage('gate', 'r1')
                self.last_out = out
                self.assertEqual(len(self.gate_calls()), 2, out)
                self.assertEqual(self.record('r1', 'gate')['exit'], 0, 'the rerun\'s exit is the recorded verdict: ' + out)

    def test_a_declared_command_other_than_the_default_script_runs(self):
        self.redeclare(command=['pwsh', '-NoProfile', '-File', '.claude/scripts/other_gate.ps1'])
        self.project_range()
        self.plan_gate(self.gate_step('PASS'))
        rc, out = self.run_planted('r1', stages=('gate',))
        self.assertEqual([run['script'] for run in self.gate_runs], ['other_gate'], out)
        self.assertEqual(self.record('r1', 'gate')['exit'], 0, out)

    def test_an_exit_the_declaration_lists_as_retry_reruns_once_with_no_verdict_line_needed(self):
        self.redeclare(retry_exits=[9])
        self.project_range()
        self.plan_gate({'stdout': 'tool fault\n', 'exit': 9}, self.gate_step('PASS'))
        rc, out = self.run_planted('r1', stages=('gate',))
        self.assertEqual(len(self.gate_calls()), 2, out)
        self.assertEqual(self.record('r1', 'gate')['exit'], 0, 'the rerun\'s exit is the recorded verdict: ' + out)

    def test_a_project_declaring_no_gate_owes_none_even_on_a_dispatched_run(self):
        self.redeclare(declared=False)
        tip = self.project_range()
        rc, out = self.run_planted('r1', dispatched=True)
        self.assertEqual(self.gate_calls(), [], out)
        self.assertEqual((self.state['checkedTo'], self.state['run']['outcome'], rc), (tip, 'green', 0), out)

    def test_a_gate_the_cap_ends_is_recorded_once_and_is_no_verdict(self):
        # A child the cap ended answers no exit code, and nothing reruns it even though its exit would be a retry.
        start = self.head()
        self.project_range()
        self.plan_gate({'stdout': '', 'exit': None}, self.gate_step('PASS'))
        self.plant_start('r1')
        self.plant_close('r1')
        began = time.time()
        self.last_out = self.mc('gate', '--repo', str(self.repo), '--run-id', 'r1', '--cap-minutes', '10')[1]
        wall, kill = time.time() - began, 600 * main_check.KILL_SHARE
        self.assertEqual(len(self.gate_calls()), 1, self.last_out)
        (_, cap, options), = self.caps
        self.assertTrue(kill - wall - 1 <= cap <= kill, 'the gate hands its child its share of --cap-minutes: %r' % cap)
        self.assertEqual(options, {}, 'the gate runs at the priority its caller has')
        self.assertTrue(self.record('r1', 'gate')['timedOut'], self.last_out)
        rc, out = self.stage('finalize', 'r1')
        self.assertEqual((self.state['checkedTo'], self.state['run']['outcome']), (start, 'no-verdict'), out)
        self.assertIn('killed by its cap', self.state['run']['detail'], out)


class GateOwed(unittest.TestCase):
    """The gate-owed predicate (moved from test_land_run.py, land_run.ps1's `LAND stage=gate` branch): its table, on
    planted changed paths."""

    OUTPUTS = ('out/baseline.json', 'out/durations.json')

    def test_a_path_owes_the_gate_unless_it_is_harness_an_ignore_file_a_claude_only_attribute_or_a_declared_output(self):
        claude_attr = ['.claude/baseline.lock.json merge=baseline-lock']
        rows = [
            ('a change outside the harness', ['project.godot'], [], True),
            ('.claude', ['.claude/notes.md'], [], False),
            ('.github', ['.github/workflows/other.yml'], [], False),
            ('markdown', ['docs/readme.md'], [], False),
            ('markdown in capitals', ['NOTES.MD'], [], False),
            ('.gitignore', ['.gitignore'], [], False),
            ('.searchignore', ['.searchignore'], [], False),
            ('.gitattributes naming only .claude paths', ['.gitattributes'], claude_attr, False),
            ('.gitattributes naming a path outside .claude', ['.gitattributes'], claude_attr + ['*.cs eol=crlf'], True),
            ('the declared outputs only', ['out/baseline.json', 'out/durations.json'], [], False),
            ('a declared output and any other path', ['out/baseline.json', 'out/Other.cs'], [], True),
            ('an empty range', [], [], False),
        ]
        for label, changed, attrs, owed in rows:
            with self.subTest(label):
                self.assertEqual(main_check.paths_owe_gate(changed, attrs, self.OUTPUTS), owed)

    def test_a_dispatched_run_owes_the_gate_on_any_tree(self):
        self.assertEqual(main_check.gate_owed('no-repo-is-read', 'a', 'a', dispatched=True)[0], True)


class FirstFailureLine(unittest.TestCase):
    """The line a red's row opens with, on a real pytest run's shape (`pytest -q`: progress, failure sections, the short
    summary) and on the unittest and TAP forms."""

    PYTEST = (
        '.FF                                                                      [100%]\n'
        '=================================== FAILURES ===================================\n'
        '________________________________ test_fail_1 ________________________________\n'
        '\n'
        '    def test_fail_1():\n'
        '>       assert 1 == 2\n'
        'E       assert 1 == 2\n'
        '\n'
        'test_many.py:3: AssertionError\n'
        '________________________________ test_fail_2 ________________________________\n'
        '\n'
        '    def test_fail_2():\n'
        '>       assert 2 == 3\n'
        'E       assert 2 == 3\n'
        '\n'
        'test_many.py:7: AssertionError\n'
        '=========================== short test summary info ============================\n'
        'FAILED test_many.py::test_fail_1 - assert 1 == 2\n'
        'FAILED test_many.py::test_fail_2 - assert 2 == 3\n'
        '2 failed, 1 passed in 0.21s\n')

    def test_a_pytest_lane_red_opens_with_its_first_failing_test_and_its_assertion(self):
        self.assertEqual(main_check.first_failure_line(self.PYTEST), 'FAILED test_many.py::test_fail_1 - assert 1 == 2')

    def test_a_pytest_collection_error_summary_line_names_its_file(self):
        detail = ('ERROR collecting test_x.py\nImportError: no module\n'
                  'ERROR test_x.py - ImportError: no module\n1 error in 0.1s\n')
        self.assertEqual(main_check.first_failure_line(detail), 'ERROR test_x.py - ImportError: no module')

    def test_a_pytest_run_with_no_summary_opens_with_its_last_failure_line(self):
        lines = [l for l in self.PYTEST.splitlines() if not l.startswith(('FAILED', '===== short'))]
        self.assertEqual(main_check.first_failure_line('\n'.join(lines)), 'test_many.py:7: AssertionError')

    def test_the_other_forms_keep_their_failure_line(self):
        errored = ('..E.\n' + '=' * 70 + '\nERROR: test_case (__main__.Seat.test_case)\n' + '-' * 70
                   + '\nTraceback (most recent call last):\n  File "proof.py", line 9, in test_case\n'
                   '    env.pop("X")\nKeyError: \'X\'\n\n' + '-' * 70 + '\nRan 4 tests in 1.000s\n\nFAILED (errors=1)')
        rows = [
            ('unittest FAIL line before its count', 'setup\nFAIL: test_a (m.C)\nTraceback\nFAILED (failures=1)\n', 'FAIL: test_a (m.C)'),
            ('unittest error above its count', errored, "KeyError: 'X'"),
            ('unittest count alone is no pytest summary', 'ran 3\nFAILED (failures=1)\n', 'ran 3'),
            ('tap not ok', '1..2\nok 1 a\nnot ok 2 b\n', 'not ok 2 b'),
            ('a dotted exception line', 'Traceback (most recent call last):\n  File "x.py", line 1\n'
             'subprocess.CalledProcessError: Command failed\n', 'subprocess.CalledProcessError: Command failed'),
            ('no marked line', 'one\ntwo\n', 'two'),
        ]
        for label, detail, first in rows:
            with self.subTest(label):
                self.assertEqual(main_check.first_failure_line(detail), first)


class GateEcho(unittest.TestCase):
    """The gate lines the main check echoes into its job log: the counts and the lock facts a BUSY verdict rests on."""

    def test_the_job_log_keeps_the_counts_and_every_lock_line_the_verdict_rests_on(self):
        kept = ['TOTAL passed=12046 failed=0 baseline=12046 sentinel=1000 elapsed=282.4s lockwait=1.2s',
                'LOCKWAIT_TOTAL_MS=1200',
                'LOCKED label=Integration_B4 lock=runtime-slots dur=3001s wait=2999s',
                'BUSY site=locked lock=runtime-slots holder=slot pid=41 waited=0s others=0 next="re-invoke with -RetryOnly"',
                'BATCH 1/15 label=Integration_B1 status=GREEN passed=12 failed=0 elapsed=37.2s expected=24.7s']
        for line in kept:
            with self.subTest(line):
                self.assertIsNotNone(main_check.GATE_ECHO.match(line))

    def test_an_indented_or_unrelated_gate_line_stays_out_of_the_job_log(self):
        for line in ('  TOTAL passed=1 failed=0', 'PLAN batches=15 units=75 target=60s', 'COMPLETENESS=FULL'):
            with self.subTest(line):
                self.assertIsNone(main_check.GATE_ECHO.match(line))


class DiffReads(StageCase):
    """The git read under the gate-owed table: the names a range changes and the lines a `.gitattributes` edit changes,
    from a real diff."""

    def owed(self, dispatched=False, **files):
        before = self.head()
        if files:
            self.commit_as('change', **files)
        return main_check.gate_owed(str(self.repo), before, self.head(), dispatched)[0]

    def test_a_real_range_owes_the_gate_by_its_changed_paths_and_attribute_lines(self):
        self.redeclare(outputs=['out/gate_report.json'])
        self.assertTrue(self.owed(**{'project.godot': 'config\n'}))
        self.assertFalse(self.owed(**{'.claude__notes.md': 'x\n'}))
        self.assertFalse(self.owed(**{'out__gate_report.json': '{}\n'}))
        self.assertTrue(self.owed(**{'out__other_report.json': '{}\n'}))
        self.commit_as('attrs', **{'.gitattributes': '* text=auto eol=lf\n'})
        self.assertFalse(self.owed(**{'.gitattributes': '* text=auto eol=lf\n.claude/baseline.lock.json merge=baseline-lock\n# harness merge drivers\n'}))
        self.assertTrue(self.owed(**{'.gitattributes': '* text=auto eol=lf\n.claude/baseline.lock.json merge=baseline-lock\n# harness merge drivers\n*.cs eol=crlf\n'}))
        self.assertFalse(self.owed(), 'an empty range owes nothing')
        self.assertTrue(self.owed(dispatched=True), 'a dispatched run owes the gate on an empty range')


class Status(StageCase):
    """`status()` and `--status`: the one health line `/session_end` prints, read from the local state ref."""

    def health(self, now=None):
        self.publish_state()
        return main_check.status(str(self.repo), now=now)

    def run_rec(self, start, outcome='green', end=True, stage='finalize', cap=3600):
        return {'id': 'r0', 'start': iso(start), 'liveUntil': iso(start - cap), 'end': iso(start - 1) if end else None,
                'stage': stage, 'outcome': outcome, 'detail': None, 'wall': None}

    def now_plus(self, seconds):
        return time.time() + seconds

    def test_clean_and_current_gives_nothing(self):
        self.seed_state(self.tips[-1], run=self.run_rec(60))
        self.assertIsNone(self.health())

    def test_a_lag_older_than_the_last_runs_cap_with_no_live_run_gives_the_lag_form(self):
        self.land('later', **{'.claude__later.md': 'x\n'})
        self.seed_state(self.base, run=self.run_rec(60, cap=3600))
        line = self.health(now=self.now_plus(2 * 3600))
        self.assertIsNotNone(line)
        self.assertIn('checked to ' + self.base[:8], line)
        self.assertIn('1 behind origin/main', line)
        self.assertIn('last run green', line)

    def test_a_last_run_with_no_verdict_gives_its_form_at_once(self):
        self.land('later', **{'.claude__later.md': 'x\n'})
        self.seed_state(self.base, run=self.run_rec(60, outcome='no-verdict'))
        line = self.health(now=self.now_plus(60))
        self.assertIsNotNone(line)
        self.assertIn('last run no-verdict', line)

    def test_a_lag_inside_the_cap_after_a_verdict_gives_nothing(self):
        self.land('later', **{'.claude__later.md': 'x\n'})
        self.seed_state(self.base, run=self.run_rec(60, cap=3600))
        self.assertIsNone(self.health(now=self.now_plus(60)))

    def test_no_state_branch_gives_never_checked(self):
        self.assertEqual(main_check.status(str(self.repo)), 'main: never checked')

    def test_a_malformed_state_file_gives_the_unreadable_form(self):
        self.move_ref(self.repo / '.git', main_check.STATE_REF,
                      _git_fixture.commit_tree(self.repo, {'main_check.json': 'not json\n'}, 'malformed'))
        line = main_check.status(str(self.repo))
        self.assertIsNotNone(line)
        self.assertIn('main: check state unreadable (', line)

    def test_an_unended_run_past_its_live_until_gives_the_stopped_form(self):
        self.land('later', **{'.claude__later.md': 'x\n'})
        self.seed_state(self.base, run=self.run_rec(7200, end=False, stage='gate', cap=3600))
        self.assertEqual(self.health(), 'main: check stopped at gate')

    def test_an_unended_run_before_its_live_until_gives_nothing(self):
        self.land('later', **{'.claude__later.md': 'x\n'})
        self.seed_state(self.base, run=self.run_rec(60, end=False, stage='gate', cap=3600))
        self.assertIsNone(self.health())

    def test_an_unreadable_linux_source_gives_the_linux_lanes_form(self):
        doc = self.state_doc(self.tips[-1], run=self.run_rec(60))
        doc['sources']['baselineLinux'] = {'readAt': iso(0), 'status': 'unreadable', 'reason': 'planted', 'pendingSha': None}
        self.publish_state(doc)
        self.assertEqual(main_check.status(str(self.repo)), 'main: linux lanes unreadable (planted)')

    def test_status_flag_prints_the_line_and_exits_zero(self):
        self.land('later', **{'.claude__later.md': 'x\n'})
        self.seed_state(self.base, run=self.run_rec(60, outcome='no-verdict'))
        self.publish_state()
        rc, out = self.mc('--status', '--repo', str(self.repo))
        self.assertEqual(rc, 0, out)
        self.assertIn('last run no-verdict', out)


@unittest.skipIf(PLATFORM == 'linux', 'the baseline Linux lane stands in for Linux only where the main check runs off Linux')
class BaselineLinuxSource(StageCase):
    """The finalize stage reads the baseline repo's Linux lanes for the lock's `synced_commit` and records their
    reds as `platform: linux` rows (reference/rules/harness_land_and_close.md §Land and main check). Each case plants a fake `gh`; no case
    reaches the network."""

    def install_fake_gh(self, plan):
        """Every `gh` answer comes from one planted plan, so no case reaches the network; `unreadable` fails every call.
        `GhRead` drives the real `gh_read` (a `.cmd` shim, a missing gh) that this stands in for."""
        self.gh_plan = plan
        patch.object(main_check, 'gh_read', self.fake_gh).start()

    def fake_gh(self, args, timeout=None):
        plan = self.gh_plan
        if plan.get('unreadable'):
            return 1, '', 'gh: HTTP 500'
        if args[:2] == ['run', 'list']:
            return 0, json.dumps(plan.get('runs', [])), ''
        if args[:2] == ['run', 'view']:
            if plan.get('log_unreadable'):
                return 1, '', 'gh: HTTP 500'
            return 0, Path(plan['log']).read_text(encoding='utf-8', errors='replace'), ''
        if args[:1] == ['api']:
            return 0, plan.get('message', '') + '\n', ''
        return 1, '', 'fake gh: unsupported ' + ' '.join(args)

    def plant_baseline(self, sha=BASELINE_SHA, log=None, **plan):
        """Commit the lock pin for `sha` to the tip, and answer `gh` from `plan` (plus the run for `sha`)."""
        self.write('.claude/baseline.lock.json', json.dumps({
            'baseline_repo': 'https://github.com/%s.git' % BASELINE_SLUG, 'baseline_ref': 'main',
            'synced_commit': sha, 'schema': 2}))
        plan.setdefault('runs', [{'databaseId': 7, 'headSha': sha, 'status': 'completed',
                                  'conclusion': 'failure', 'event': 'push'}])
        plan.setdefault('message', 'baseline publish\n\nClaude-Session: sess-linux\n')
        if log is not None:
            plan['log'] = str(log)
        self.install_fake_gh(plan)

    def linux_rows(self):
        return [r for r in self.state['rows'] if r['platform'] == 'linux']

    def source(self):
        return self.state['sources']['baselineLinux']

    RED_PROOFS = ('test_bash_length_guard.py', 'test_bounded_run_timing.py', 'test_sample_held.ps1',
                  'test_sidecar_usage_limit.sh')

    def land_proofs(self, names=RED_PROOFS):
        self.land('the proofs exist here', **{'.claude__tests__' + name: 'print("ok")\n' for name in names})

    def edited_log(self, edit):
        """The captured run's log with `edit(line)` applied to each line; a None drops the line."""
        log = Path(self.aux.name) / 'edited.log'
        lines = (edit(line) for line in fixture_lines('baseline_linux_failed.log'))
        log.write_text(''.join(line + '\n' for line in lines if line is not None), encoding='utf-8')
        return log

    def test_the_captured_red_run_becomes_one_linux_row_per_failed_proof(self):
        self.plant_baseline(log=FIXTURES / 'baseline_linux_failed.log')
        self.land_proofs()
        rc, out = self.run_planted('r1')
        rows = {r['name']: r for r in self.linux_rows()}
        self.assertEqual(sorted(rows), list(self.RED_PROOFS), out)
        self.assertEqual({(r['kind'], r['commit'], r['session'], r['cause'], r['clearedAt']) for r in rows.values()},
                         {('proof', BASELINE_SHA, 'sess-linux', None, None)}, out)
        self.assertIn('FAIL route', rows['test_bash_length_guard.py']['firstLine'], 'the row names the failing case')
        self.assertEqual((self.source()['status'], self.source()['pendingSha']), ('ok', None), out)

    def test_a_red_proof_the_tip_does_not_track_opens_no_linux_row(self):
        self.plant_baseline(log=FIXTURES / 'baseline_linux_failed.log')
        self.land_proofs(['test_bounded_run_timing.py'])
        rc, out = self.run_planted('r1')
        self.assertEqual([r['name'] for r in self.linux_rows()], ['test_bounded_run_timing.py'], out)

    def assert_unreadable(self, log, rows, **plan):
        self.plant_baseline(log=log, **plan)
        self.land_proofs()
        rc, out = self.run_planted('r1')
        self.assertEqual(self.source()['status'], 'unreadable', out)
        self.assertTrue(self.source()['reason'], out)
        self.assertEqual(sorted(r['name'] for r in self.linux_rows()), rows, out)

    def test_a_summary_naming_fewer_proofs_than_pytest_counted_is_unreadable(self):
        """The names read still open rows."""
        self.assert_unreadable(
            self.edited_log(lambda l: None if 'test_sidecar_usage_limit.sh::proof' in l else l),
            ['test_bash_length_guard.py', 'test_bounded_run_timing.py', 'test_sample_held.ps1'])

    def test_a_summary_in_an_unknown_form_is_unreadable(self):
        self.assert_unreadable(self.edited_log(lambda l: l.replace('short test summary info', 'failures, briefly')), [])

    def test_a_red_run_whose_log_names_no_proof_is_unreadable(self):
        self.assert_unreadable(self.edited_log(lambda l: l if 'lane result' in l else None), [])

    def test_a_red_run_whose_log_cannot_be_fetched_is_unreadable(self):
        self.assert_unreadable(FIXTURES / 'baseline_linux_failed.log', [], log_unreadable=True)

    def test_a_windows_pass_of_the_same_proof_leaves_the_linux_row_open(self):
        self.plant_baseline(log=FIXTURES / 'baseline_linux_failed.log',
                            runs=[{'databaseId': 8, 'headSha': BASELINE_SHA, 'status': 'in_progress',
                                   'conclusion': None, 'event': 'push'}])
        self.land('the proof exists here', **{'.claude__tests__test_case_pool.py': 'print("ok")\n'})
        self.seed_state(self.base, rows=[self.row('test_case_pool.py', platform='linux', commit='a' * 40)])
        rc, out = self.run_planted('r1', {'proofs': ['test_case_pool.py']})
        rows = self.linux_rows()
        self.assertEqual([(r['name'], r['clearedAt']) for r in rows], [('test_case_pool.py', None)], out)

    def test_a_later_green_run_clears_the_linux_rows(self):
        later = 'b' * 40
        self.plant_baseline(sha=later, runs=[{'databaseId': 9, 'headSha': later, 'status': 'completed',
                                              'conclusion': 'success', 'event': 'push'}])
        self.land('the baseline moved on', **{'.claude__notes.md': 'a\n'})
        self.seed_state(self.base, rows=[self.row('test_case_pool.py', platform='linux', commit='a' * 40)])
        rc, out = self.run_planted('r1')
        self.assertEqual([r['clearedBy'] for r in self.linux_rows()], [later], out)
        self.assertEqual(self.source()['status'], 'ok', out)

    def test_a_later_red_run_that_does_not_name_a_proof_leaves_its_row_open(self):
        """A lane that never ran a proof does not name it either: absence is not a pass."""
        later = 'c' * 40
        self.plant_baseline(sha=later, log=FIXTURES / 'baseline_linux_failed.log',
                            runs=[{'databaseId': 11, 'headSha': later, 'status': 'completed',
                                   'conclusion': 'failure', 'event': 'push'}])
        self.land('the baseline moved on', **{'.claude__notes.md': 'a\n'})
        self.seed_state(self.base, rows=[self.row('test_case_pool.py', platform='linux', commit='a' * 40)])
        rc, out = self.run_planted('r1')
        self.assertEqual([r['clearedAt'] for r in self.linux_rows()], [None], out)

    def test_an_in_progress_run_sets_pending_and_writes_no_row(self):
        self.plant_baseline(log=FIXTURES / 'baseline_linux_failed.log',
                            runs=[{'databaseId': 10, 'headSha': BASELINE_SHA, 'status': 'in_progress',
                                   'conclusion': None, 'event': 'push'}])
        self.land('pin the baseline', **{'.claude__notes.md': 'a\n'})
        rc, out = self.run_planted('r1')
        self.assertEqual(self.linux_rows(), [], out)
        self.assertEqual((self.source()['status'], self.source()['pendingSha']), ('pending', BASELINE_SHA), out)

    def test_an_unreadable_run_keeps_the_rows_and_sets_unreadable(self):
        self.plant_baseline(unreadable=True)
        self.land('pin the baseline', **{'.claude__notes.md': 'a\n'})
        self.seed_state(self.base, rows=[self.row('test_case_pool.py', platform='linux', commit='a' * 40)])
        rc, out = self.run_planted('r1')
        rows = self.linux_rows()
        self.assertEqual([(r['name'], r['clearedAt']) for r in rows], [('test_case_pool.py', None)], out)
        self.assertEqual(self.source()['status'], 'unreadable', out)
        self.assertTrue(self.source()['reason'], out)


class PassCommand(unittest.TestCase):
    """What the close runs and what it prints about it: the pass commands, the record a pass leaves, and the line that
    shows each pass's own verdict."""

    def command(self, workers='auto'):
        return main_check.pytest_pass('folder', workers)

    def test_the_default_width_is_half_the_logical_cores_and_the_env_overrides_it(self):
        with patch.object(os, 'cpu_count', return_value=24):
            self.assertEqual(main_check.close_workers({}), '12')
            self.assertEqual(main_check.close_workers({'MAIN_CHECK_WORKERS': '5'}), '5')
        with patch.object(os, 'cpu_count', return_value=1):
            self.assertEqual(main_check.close_workers({}), '1', 'a width is never zero')
        with patch.object(os, 'cpu_count', return_value=None):
            self.assertEqual(main_check.close_workers({}), '1')

    def test_the_parallel_pass_runs_the_tests_folder_at_the_asked_width(self):
        command, junit = self.command(workers='7')
        self.assertEqual(command[command.index('-n') + 1], '7')
        self.assertEqual(command[-1], '.claude/tests')
        self.assertIn('--junitxml=' + junit, command)

    def test_a_quiet_pass_ends_on_a_bare_summary_and_the_close_prints_it_with_the_exit(self):
        tail = '\n'.join(fixture_lines('close_quiet_tail.log')) + '\n'
        line = main_check.pass_line(1, tail)
        self.assertIn('29 failed, 2673 passed, 59 skipped in 1338.64s (0:22:18)', line)
        self.assertIn('exit 1', line)
        self.assertIn('killed', main_check.pass_line(None, '..\n'))
        self.assertIn('no output', main_check.pass_line(3, ''))

    def test_the_echo_streams_a_failure_line_and_not_a_progress_line(self):
        shown = [l for l in fixture_lines('close_quiet_tail.log') if main_check.CLOSE_ECHO.match(l)]
        self.assertEqual(shown, [l for l in fixture_lines('close_quiet_tail.log') if l.startswith('FAILED ')])
        self.assertIsNone(main_check.CLOSE_ECHO.match('....s......F..                 [ 12%]'))


class WorkflowFile(unittest.TestCase):
    """The real workflow: its three steps run the stages in order, the later two always, one run at a time."""

    # Read from the commit: a close proves in a sparse `.claude` checkout that holds no `.github`. A repository
    # that has not installed the workflow (the baseline and its profiles) ships only the template it installs from.
    # `./` is relative to ROOT, which the baseline repository nests below its own root; a freshly bootstrapped
    # project has staged its install but holds no commit yet, so the index answers when HEAD cannot.
    _spec = next(rev + path for rev in ('HEAD:./', ':./')
                 for path in ('.github/workflows/main_check.yml', '.claude/templates/workflows/main_check.yml')
                 if subprocess.run(['git', '-C', str(ROOT), 'cat-file', '-e', rev + path],
                                   capture_output=True).returncode == 0)
    text = subprocess.run(['git', '-C', str(ROOT), 'show', _spec],
                          capture_output=True, text=True, encoding='utf-8', check=True).stdout

    def test_the_three_steps_run_the_stages_in_order_and_gate_and_finalize_always_run(self):
        self.assertEqual(re.findall(r'main_check\.py (close|gate|finalize) ', self.text), ['close', 'gate', 'finalize'])
        steps = re.split(r'\n      - name: ', self.text)[2:]
        self.assertEqual([('if: always()' in step) for step in steps], [False, True, True])

    def test_the_workflow_exports_no_environment(self):
        """Every name the job exports reaches each proof's launch profile, so a per-run value (the run id) would key
        every pass to its own run; the run id goes on the command line instead."""
        self.assertNotRegex(self.text, r'(?m)^\s*env:', 'the workflow exports an env block')

    def test_one_run_goes_at_a_time_and_a_pending_run_is_never_cancelled(self):
        self.assertIn('group: main-check', self.text)
        self.assertIn('cancel-in-progress: false', self.text)

    def test_it_runs_on_the_declared_runner_for_pushes_to_main_and_manual_dispatch(self):
        self.assertIn('runs-on: ${{ fromJSON(vars.MAIN_CHECK_RUNNER) }}', self.text)
        self.assertIn('branches: [main]', self.text)
        self.assertIn('workflow_dispatch:', self.text)

    def test_the_job_timeout_main_check_reads_covers_every_step(self):
        steps = [int(m) for m in re.findall(r'^        timeout-minutes: (\d+)$', self.text, re.M)]
        self.assertEqual(len(steps), 3)
        self.assertGreaterEqual(main_check.parse_job_minutes(self.text), sum(steps))


class GhRead(unittest.TestCase):
    """`gh_read` spawns a `gh` that is a .cmd shim on Windows: CreateProcess applies no PATHEXT, and cmd.exe re-parses
    the arguments it is handed, so the call goes through `_msys.resolve_argv` and never through a shell string."""

    def setUp(self):
        self.main_check = main_check
        self.tmp = tempfile.TemporaryDirectory(prefix='gh_read_')
        self.addCleanup(self.tmp.cleanup)
        self.bin = Path(self.tmp.name) / 'bin'
        self.bin.mkdir()
        self.log = Path(self.tmp.name) / 'ran.txt'
        (self.bin / 'gh.cmd').write_bytes(('@echo off\r\necho gh-ran %%1>>"%s"\r\n' % self.log).encode())
        env = patch.dict(os.environ, {'PATH': str(self.bin) + os.pathsep + os.environ.get('PATH', '')})
        env.start()
        self.addCleanup(env.stop)

    @unittest.skipUnless(os.name == 'nt', 'a .cmd shim is a Windows shape')
    def test_a_gh_cmd_shim_runs_with_its_arguments(self):
        code, _out, err = self.main_check.gh_read(['run', 'list'])
        self.assertEqual(code, 0, err)
        self.assertIn('gh-ran run', self.log.read_text())

    @unittest.skipUnless(os.name == 'nt', 'cmd.exe re-parses a .cmd shim\'s arguments')
    def test_an_argument_cmd_exe_would_re_parse_is_refused_not_run(self):
        code, out, err = self.main_check.gh_read(['x"&echo INJECTED'])
        self.assertIsNone(code)
        self.assertNotIn('INJECTED', out)
        self.assertFalse(self.log.exists(), 'the shim ran')
        self.assertIn('cmd.exe', err)

    def test_a_missing_gh_reads_as_unreadable(self):
        with patch.dict(os.environ, {'PATH': str(self.tmp.name)}):
            code, _out, err = self.main_check.gh_read(['run', 'list'])
        self.assertIsNone(code)
        self.assertIn('gh', err)


class SweepRunFolders(unittest.TestCase):
    def test_run_folders_older_than_two_weeks_go_and_the_kept_one_stays(self):
        with tempfile.TemporaryDirectory(prefix='main_check_sweep_') as tmp:
            runs = Path(main_check.runs_root(tmp))
            for name, age in (('ancient', 15), ('recent', 3), ('current', 40)):
                (runs / name).mkdir(parents=True)
                (runs / name / 'start.json').write_text('{}')
                past = time.time() - age * 86400
                os.utime(runs / name / 'start.json', (past, past))
                os.utime(runs / name, (past, past))
            main_check.sweep_run_dirs(tmp, 'current')
            self.assertEqual(sorted(p.name for p in runs.iterdir()), ['current', 'recent'])


class RunLogged(unittest.TestCase):
    def test_the_cap_ends_a_real_child_with_no_exit_code_and_a_matching_line_streams_as_it_appears(self):
        child = [sys.executable, '-c', 'import time; print("FAILED planted::proof - fail", flush=True); '
                 'print("progress", flush=True); time.sleep(60)']
        shown = io.StringIO()
        # The killed child's log can stay locked a moment after it ends on Windows; the folder's removal decides nothing.
        with tempfile.TemporaryDirectory(prefix='run_logged_', ignore_cleanup_errors=True) as tmp, \
                contextlib.redirect_stdout(shown):
            code, out = REAL_RUN_LOGGED(child, cwd=tmp, env=dict(os.environ), log_path=os.path.join(tmp, 'log', 'x.log'),
                                        echo=main_check.CLOSE_ECHO, cap_seconds=3)
        self.assertIsNone(code, 'the cap ended the sleeping child: a child that ran out its sleep answers 0')
        self.assertIn('FAILED planted::proof - fail', out)
        self.assertEqual(shown.getvalue().splitlines(), ['  FAILED planted::proof - fail'])


class CloseLanes(unittest.TestCase):
    def test_a_one_worker_pass_takes_no_lane(self):
        planned = ([sys.executable, '-m', 'pytest', '-q', '-n', '1', '.claude/tests'], 'close_parallel.xml')
        with patch.object(main_check.machine_slots, 'take', side_effect=AssertionError('one process takes no lane')):
            with main_check.close_lanes(planned, time.time() + 30) as (loan, command):
                self.assertEqual((loan, command), ({}, planned[0]))

    def test_a_wide_pass_is_sized_to_the_lanes_granted_and_returns_them(self):
        import machine_slots
        command = [sys.executable, '-m', 'pytest', '-q', '-n', '8', '.claude/tests']
        with tempfile.TemporaryDirectory(prefix='close_lanes_', ignore_cleanup_errors=True) as tmp, \
                patch.dict(os.environ, {'HARNESS_SLOT_DIR': tmp, 'HARNESS_MACHINE_SLOTS': '5',
                                        'HARNESS_MACHINE_ROOT': tmp}):
            os.environ.pop('HARNESS_SLOT_BUDGET', None)
            with main_check.close_lanes((command, 'close_parallel.xml'), time.time() + 30) as (loan, sized):
                self.assertEqual(loan['HARNESS_SLOT_BUDGET'], '1')
                self.assertEqual(machine_slots.pytest_workers(sized), 5, sized)
            self.assertEqual(machine_slots.busy_lanes(tmp, 5, []), 0, 'the close returns its lanes')

    def test_a_pass_waits_for_lanes_no_longer_than_it_takes_alone(self):
        import machine_slots
        command = [sys.executable, '-m', 'pytest', '-q', '-n', '8', '.claude/tests']
        with tempfile.TemporaryDirectory(prefix='close_lanes_', ignore_cleanup_errors=True) as tmp, \
                patch.dict(os.environ, {'HARNESS_SLOT_DIR': tmp, 'HARNESS_MACHINE_SLOTS': '5',
                                        'HARNESS_MACHINE_ROOT': tmp}):
            os.environ.pop('HARNESS_SLOT_BUDGET', None)
            held = machine_slots.take(False, 5)
            try:
                for alone, cap, runs in ((0.5, 30, True), (30, 0.5, False), (None, 0.5, False)):
                    with self.subTest(alone=alone, cap=cap), \
                            main_check.close_lanes((command, 'x.xml'), time.time() + cap, alone=alone) as (loan, sized):
                        self.assertEqual(loan, {} if runs else None)
                        self.assertEqual(machine_slots.pytest_workers(sized), 1 if runs else 8)
            finally:
                machine_slots.release_all(held)

    def test_a_pass_alone_takes_the_sum_of_its_recorded_times(self):
        from _proof_runner import passes
        known = {'test_a.py': 10.0, 'test_b.py': 30.0}
        with patch.object(passes, 'read_known', lambda claude_dir: known):
            for proofs, expected in ((['.claude/tests/test_a.py', '.claude/tests/test_b.py'], 40.0),
                                     (['.claude/tests/test_a.py', '.claude/tests/test_b.py', '.claude/tests/test_new.py'], 60.0),
                                     (['.claude/tests/test_new.py'], None), (None, None)):
                self.assertEqual(passes.alone_seconds('.claude', proofs), expected, proofs)


def priority_of(proc):
    """The Windows priority class (a nice value elsewhere) of `proc`, or of this process for None."""
    if os.name == 'nt':
        import ctypes
        k32 = ctypes.WinDLL('kernel32')
        k32.GetCurrentProcess.restype = ctypes.c_void_p
        k32.GetPriorityClass.argtypes = [ctypes.c_void_p]
        return k32.GetPriorityClass(k32.GetCurrentProcess() if proc is None else int(proc._handle))
    return os.getpriority(os.PRIO_PROCESS, 0 if proc is None else proc.pid)


CHILD_PRIORITY = """import ctypes, os, sys
if os.name == 'nt':
    k32 = ctypes.WinDLL('kernel32')
    k32.GetCurrentProcess.restype = ctypes.c_void_p
    k32.GetPriorityClass.argtypes = [ctypes.c_void_p]
    got = k32.GetPriorityClass(k32.GetCurrentProcess())
else:
    got = os.getpriority(os.PRIO_PROCESS, 0)
open(sys.argv[1], 'w').write(str(got))
"""


def _suspended(proc, seconds):
    """Hold `proc` off the CPU for `seconds`, as higher-priority work holds a lower-priority process."""
    if os.name == 'nt':
        import ctypes
        ntdll = ctypes.WinDLL('ntdll')
        ntdll.NtSuspendProcess.argtypes = ntdll.NtResumeProcess.argtypes = [ctypes.c_void_p]
        ntdll.NtSuspendProcess(int(proc._handle))
        time.sleep(seconds)
        ntdll.NtResumeProcess(int(proc._handle))
    else:
        import signal
        os.kill(proc.pid, signal.SIGSTOP)
        time.sleep(seconds)
        os.kill(proc.pid, signal.SIGCONT)


class CloseStage(StageCase):
    """The close stage over planted state: the checkout, the submodule update and the child it starts."""

    def test_a_live_pass_runs_at_the_priority_the_close_was_started_at(self):
        # Below-normal passes are starved whenever normal-priority work fills every core, so each proof that
        # decides on a wall-clock bound turns red. Measured by the pass child itself.
        self.write(ADAPTATION, json.dumps({}))
        self.commit_as('seed')
        self.push()
        self.live = ('close',)
        seen = Path(self.aux.name) / 'child_priority.txt'

        def planted(folder, workers, proofs=None):
            return [sys.executable, '-c', CHILD_PRIORITY, str(seen)], os.path.join(folder, 'close_probe.xml')

        with patch.object(main_check, 'pytest_pass', planted):
            self.mc('close', '--repo', str(self.repo), '--run-id', 'r1', '--cap-minutes', '10')
        self.assertEqual(seen.read_text(), str(priority_of(None)))

    def test_a_close_holds_its_worker_count_loans_it_to_its_proofs_and_returns_it(self):
        # A consumer's e2e test under an exclusive hold went red beside a 12-worker close that held no lane.
        import machine_slots
        self.write(ADAPTATION, json.dumps({}))
        self.commit_as('seed')
        self.push()
        self.plan_close()
        pool = str(Path(self.aux.name) / 'slots')
        seen = []

        def charged(cmd, *, env, **kwargs):
            seen.append((machine_slots.busy_lanes(pool, 6, []), env.get('HARNESS_SLOT_BUDGET')))
            return self.run_child(cmd, env=env, **kwargs)
        with patch.dict(os.environ, {'HARNESS_SLOT_DIR': pool, 'HARNESS_MACHINE_ROOT': pool, 'HARNESS_MACHINE_SLOTS': '6',
                                     'MAIN_CHECK_WORKERS': '4'}), patch.object(main_check, 'run_logged', charged):
            os.environ.pop('HARNESS_SLOT_BUDGET', None)
            self.stage('close', 'r1', '--dispatched')
        self.assertEqual(seen, [(4, '1')])
        self.assertEqual(machine_slots.busy_lanes(pool, 6, []), 0, 'the close returns its lanes')

    def test_a_pass_whose_lanes_never_came_does_not_run_and_the_close_has_no_verdict(self):
        self.write(ADAPTATION, json.dumps({}))
        self.commit_as('seed')
        self.push()
        self.plan_close()
        ran = []
        with patch.object(main_check.machine_slots, 'take', lambda *a, **k: None), \
                patch.dict(os.environ, {'MAIN_CHECK_WORKERS': '4'}), \
                patch.object(main_check, 'run_logged', lambda cmd, **kwargs: ran.append(cmd)):
            self.stage('close', 'r1', '--dispatched')
        doc = self.record('r1', 'close')
        self.assertEqual(ran, [], 'a pass runs only inside its lanes')
        self.assertIsNone(doc['record'])
        self.assertIn('lanes', doc['cause'])


    def test_the_close_record_keeps_the_wait_for_its_lanes_and_where_the_wait_went(self):
        # Run 50560406291-1 waited 263 s for lanes before its first case; only the job log said so, and it is not kept.
        self.write(ADAPTATION, json.dumps({}))
        self.commit_as('seed')
        self.push()
        self.plan_close()

        def taking(*args, split=None, **kwargs):
            (split if split is not None else {}).update(behind=0.0, collect=250.5)
            return []
        with patch.object(main_check.machine_slots, 'take', taking), patch.dict(os.environ, {'MAIN_CHECK_WORKERS': '4'}):
            self.stage('close', 'r1', '--dispatched')
        waited = self.record('r1', 'close')['laneWait']
        self.assertEqual(waited['split'], {'behind': 0.0, 'collect': 250.5})
        self.assertGreaterEqual(waited['seconds'], 0, 'the seconds are measured around the take, the pass count aside')

    def test_a_close_whose_lanes_never_came_still_records_the_wait(self):
        self.write(ADAPTATION, json.dumps({}))
        self.commit_as('seed')
        self.push()
        self.plan_close()

        def taking(*args, split=None, **kwargs):
            (split if split is not None else {}).update(drain=9.0)
            return None
        with patch.object(main_check.machine_slots, 'take', taking), patch.dict(os.environ, {'MAIN_CHECK_WORKERS': '4'}):
            self.stage('close', 'r1', '--dispatched')
        doc = self.record('r1', 'close')
        self.assertIsNone(doc['record'])
        self.assertEqual(doc['laneWait']['split'], {'drain': 9.0})

    def test_a_real_pytest_run_becomes_red_rows_and_quarantine_lines_in_the_close_record(self):
        # The live child boundary once: no close plan, so a real pytest runs the planted tests and the junit file it wrote is read.
        self.live = ('close',)
        self.write(ADAPTATION, json.dumps({'proof_quarantine': {'test_wobbly.py': 'races its own fixture'}}))
        self.land('plant tests', **{
            '.claude__tests__test_good.py': 'def test_good():\n    pass\n',
            '.claude__tests__test_bad.py': 'def test_bad():\n    assert False, "FAIL: unit regressed"\n',
            '.claude__tests__test_broken.py': 'import not_a_real_module_for_this_proof\n',
            '.claude__tests__test_wobbly.py': 'import pytest\n\n\n@pytest.mark.xfail(strict=False, reason="quarantined")\n'
                                              'def test_wobbly():\n    assert False\n'})
        rc, out = self.stage('close', 'r1', '--dispatched')
        self.assertIn('QUARANTINE test_wobbly.py: failed (cause: races its own fixture)', out)
        close = self.record('r1', 'close')['record']
        self.assertEqual([r['proof'] for r in close['red']], ['test_bad.py', 'test_broken.py'], out)
        self.assertIn('test_good.py', close['proofs'])
        self.assertNotIn('test_wobbly.py', [r['proof'] for r in close['red']])
        self.assertIn('pytest pass exit 1:', out, 'the close prints the pass\'s own verdict line')

    def test_each_stage_sees_the_settings_env_a_session_gets_and_the_pass_reads_its_width_and_cap(self):
        self.write('.claude/settings.json', json.dumps({'env': {'MC_PROBE': 'project', 'MC_BOTH': 'project',
                                                                'MAIN_CHECK_WORKERS': '5'}}))
        self.commit_as('settings')
        self.push()
        home = Path(self.aux.name) / 'home'
        (home / '.claude').mkdir(parents=True)
        (home / '.claude' / 'settings.json').write_text(json.dumps({'env': {'MC_BOTH': 'user'}}))
        self.live = ('close',)  # a real child shows the env it was handed
        seen = Path(self.aux.name) / 'child_env.json'
        probe = [sys.executable, '-c', 'import json, os, sys; json.dump({k: os.environ.get(k) for k in ("MC_PROBE", "MC_BOTH")}, '
                 'open(sys.argv[1], "w"))', str(seen)]
        asked = []

        def planted(folder, workers, proofs=None):
            asked.append(workers)
            return probe, os.path.join(folder, 'close_probe.xml')

        env = {'USERPROFILE': str(home), 'HOME': str(home)}
        began = time.time()
        with patch.object(main_check, 'pytest_pass', planted):
            self.mc('close', '--repo', str(self.repo), '--run-id', 'r1', '--cap-minutes', '10', env=env)
        wall, deadline = time.time() - began, 600 * main_check.DEADLINE_SHARE
        (_, cap, options), = self.caps
        self.assertTrue(deadline - wall - 1 <= cap <= deadline, 'the close hands its child the rest of its deadline: %r' % cap)
        self.assertEqual(set(options), set(), 'the close runs its pytest passes at the priority its caller has')
        self.assertEqual(json.loads(seen.read_text()), {'MC_PROBE': 'project', 'MC_BOTH': 'project'})
        self.assertEqual(asked, ['5'])

    def test_the_submodule_moves_to_the_tips_gitlink_and_a_failed_update_is_no_verdict(self):
        sub = Path(self.aux.name) / 'sub'
        _git_fixture.init_repo(sub)
        s1, s2 = _git_fixture.history(sub, ({'f.txt': '1\n'}, 's1'), ({'f.txt': '2\n'}, 's2'))
        # The submodule as a clone at its first pin: `git submodule add`, a shell script on Windows, costs seconds more.
        self.git('clone', '-q', '--no-checkout', sub.as_uri(), 'vendor/sub')
        self.git('-C', 'vendor/sub', 'checkout', '-q', s1)
        self.commit_as('add the submodule', **{
            '.gitmodules': '[submodule "vendor/sub"]\n\tpath = vendor/sub\n\turl = %s\n' % sub.as_uri()})
        self.push()
        self.seed_state(self.head())
        self.git('-C', 'vendor/sub', 'checkout', '-q', s2)
        self.land('move the pin')
        self.git('-C', 'vendor/sub', 'checkout', '-q', s1)
        self.plan_close('green')
        rc, out = self.stage('close', 'r1')
        self.assertEqual(self.git('-C', 'vendor/sub', 'rev-parse', 'HEAD'), s2, out)
        self.assertNotEqual(s1, s2)
        # A pin the submodule's remote never got makes git's own update exit nonzero (a shell script on Windows, seconds a
        # run), so the second close is handed that exit: the close's decision is the exit, and the run above is the real update.
        with patch.object(main_check, 'remote_git', lambda repo, *args, **kwargs: GitResult(1, b'', b'fatal: planted unreachable pin\n')):
            rc, out = self.stage('close', 'r2')
        self.assertNotEqual(rc, 0, out)
        self.assertIn('submodule', self.record('r2', 'close')['error'], out)
        self.assertEqual(self.record('r2', 'close').get('record'), None, 'no pass ran: ' + out)


class StateBranch(MainCheckCase):
    """The state over a real remote: the fetch (a missing branch), the push and its lease, and the commit it makes."""

    def test_a_missing_state_branch_is_a_stage_failure_that_writes_nothing(self):
        self.git('push', '-q', 'origin', ':refs/heads/main-check-state')
        rc, out = self.stage('close', 'r1')
        self.assertNotEqual(rc, 0, out)
        self.assertIn('main-check-state', out)
        self.assertIsNone(self.remote_ref('main-check-state'))

    def move_state_after_the_next_fetch(self):
        """A peer writes the remote state once, right after the next fetch reads it: the stage's push then loses its
        lease. Returns the mark file the wrapper leaves when it moved the state."""
        peer_row = self.row('Peer.Tests.Pending', kind='gate', session='peer')
        peer = self.state_commit(self.state_doc(self.base, rows=[peer_row]))
        self.move_ref(self.remote, 'refs/heads/peer-state', peer)  # the remote reads this repository's objects
        wrapper = Path(self.aux.name) / 'move_state.sh'
        mark = Path(self.aux.name) / 'moved'
        wrapper.write_text('git-upload-pack "$@"\nrc=$?\nif [ ! -f "%s" ]; then touch "%s"; git --git-dir "%s" update-ref '
                           'refs/heads/main-check-state refs/heads/peer-state; fi\nexit $rc\n'
                           % (mark.as_posix(), mark.as_posix(), self.remote.as_posix()), newline='\n')
        self.git('config', 'remote.origin.uploadpack', 'sh ' + wrapper.as_posix())
        return mark

    def test_two_whole_runs_chain_over_a_real_remote_and_the_state_commit_keeps_the_branchs_other_files(self):
        self.seed_state(self.base, extra={'peer_state.json': '{"peer": 1}\n'})
        old = self.run_dir('ancient')
        old.mkdir(parents=True)
        (old / 'start.json').write_text('{}')
        past = time.time() - 15 * 86400
        os.utime(old / 'start.json', (past, past))
        os.utime(old, (past, past))
        before = self.remote_ref('main-check-state')
        first = self.land('first', session='sess-1', **{'.claude__notes.md': 'a\n'})
        self.plan_close('green')
        self.plan_gate(self.gate_step('PASS'))
        rc, out = self.whole_run('r1')
        state = self.remote_state()
        self.assertEqual((state['checkedTo'], state['run']['outcome']), (first, 'green'), out)
        started = time.mktime(time.strptime(state['run']['start'], '%Y-%m-%dT%H:%M:%SZ'))
        live = time.mktime(time.strptime(state['run']['liveUntil'], '%Y-%m-%dT%H:%M:%SZ'))
        self.assertEqual(live - started, JOB_MINUTES * 60, 'the start carries the workflow job\'s cap: ' + out)
        self.assertFalse(old.exists(), 'a close sweeps the run folders older than two weeks')
        self.assertTrue(self.run_dir('r1').exists())
        # A state commit sits on the state it read, keeps the branch's other files (the monthly census) and leaves no ref behind.
        after = self.remote_ref('main-check-state')
        remote = ['git', '--git-dir', str(self.remote)]
        chain = subprocess.run(remote + ['rev-list', '--first-parent', after], capture_output=True, text=True,
                               check=True).stdout.split()
        self.assertEqual(chain[-1], before, 'the writes chain onto the seeded state: ' + out)
        tree = subprocess.run(remote + ['ls-tree', '--name-only', after], capture_output=True, text=True,
                              check=True).stdout.split()
        self.assertEqual(sorted(tree), ['main_check.json', 'peer_state.json'], out)
        refs = self.plumb(['for-each-ref', '--format=%(refname)']).split()
        self.assertEqual([r for r in refs if not r.startswith(('refs/heads/', 'refs/remotes/'))], [], out)
        self.land('second', **{'.claude__notes.md': 'b\n'})
        self.stage('close', 'r2')
        self.assertEqual([self.record(r, 'start')['rangeStart'] for r in ('r1', 'r2')], [self.base, first])

    def test_a_lost_lease_reads_the_remote_state_reapplies_the_result_and_pushes_once_more(self):
        self.land('first', **{'.claude__notes.md': 'a\n'})
        self.plant_start('r1')
        self.plant_close('r1', self.red_record(self.red('test_unit.py')))
        mark = self.move_state_after_the_next_fetch()
        rc, out = self.stage('finalize', 'r1')
        self.assertTrue(mark.exists(), 'the wrapper moved the remote state between fetch and push: ' + out)
        state = self.remote_state()
        names = sorted(r['name'] for r in state['rows'] if r['clearedAt'] is None)
        self.assertEqual(names, ['Peer.Tests.Pending', 'test_unit.py'], out)
        self.assertEqual(state['run']['outcome'], 'red', out)

class HeldState(unittest.TestCase):
    def test_a_write_over_a_held_read_that_lost_its_lease_rereads_and_applies_to_the_moved_state(self):
        # The close writes its start from the state its first fetch read; a peer write after that read costs the lease.
        leases = []

        def push(repo, *args):
            leases.append(args[2].rsplit(':', 1)[1])
            return GitResult(1 if len(leases) == 1 else 0, b'', b'')

        with patch.object(main_check, 'load_state', lambda repo: ('moved', {'rows': ['peer']}, None)), \
                patch.object(main_check, 'state_commit', lambda repo, parent, doc: 'commit'), \
                patch.object(main_check, 'remote_git', push), contextlib.redirect_stdout(io.StringIO()):
            written = main_check.update_state('repo', lambda doc: dict(doc, run='r1'), held=('read', {'rows': []}))
        self.assertEqual((leases, written), (['read', 'moved'], {'rows': ['peer'], 'run': 'r1'}))


class CliGate(MainCheckCase):
    def test_a_failed_test_name_the_console_cannot_encode_still_records_its_row(self):
        """The Windows runner's console is cp1252: a test title holding a character it lacks must stream and record, not crash."""
        culprit = self.land('project edit', session='sess-p', **{'project.godot': 'config\n'})
        name = '[desktop] › labels.spec.ts:137:1 › opens the ▾ menu'
        self.plan_gate(self.gate_step('FAIL', '20261121-000010-10', failed=[name]))
        self.plant_start('r1')
        self.plant_close('r1')
        console = {'PYTHONIOENCODING': 'cp1252'}
        # The CLI path once: the gate and finalize are real processes on that console, and the gate is the planted pwsh script.
        outs = [self.stage(stage, 'r1', env=console, run=self.spawn) for stage in ('gate', 'finalize')]
        self.last_out = '\n'.join(o[1] for o in outs)
        self.assertEqual(self.gate_runs, [], 'the gate ran as a real process, not through the planted plan')
        self.assertNotIn('UnicodeEncodeError', self.last_out)
        rows = [r for r in self.remote_state()['rows'] if r['kind'] == 'gate']
        self.assertEqual([r['name'] for r in rows], [name], self.last_out)
        self.assertEqual(self.remote_state()['checkedTo'], culprit, self.last_out)


REUSE_PROOF = """import os
from pathlib import Path
here = Path(__file__).resolve().parent
data = (here.parents[1] / "data.txt").read_text(encoding="utf-8")
with open(os.environ["REUSE_COUNTER"], "a", encoding="utf-8") as fh:
    fh.write(data.strip() + "\\n")
"""

# A sharded proof: each child writes the shard it ran and fails only the shard `SHARD_RED` names.
SHARD_PROOF = """import os
with open(os.environ["SHARD_COUNTER"], "a", encoding="utf-8") as fh:
    fh.write(os.environ["HARNESS_PROOF_SHARD"] + "\\n")
if os.environ.get("SHARD_RED") == os.environ["HARNESS_PROOF_SHARD"]:
    raise SystemExit(1)
"""


CATALOG = {
    '.claude/tools/alpha.py': 'def a():\n    return 1\n',
    '.claude/tools/beta.py': 'def b():\n    return 2\n',
    '.claude/tools/shared.py': 'def s():\n    return 3\n',
    '.claude/data/alpha.json': '{}\n',
    '.claude/tests/test_alpha.py': 'import alpha\nDATA = ".claude/data/alpha.json"\n',
    '.claude/tests/test_beta.py': 'import beta\n',
    '.claude/tests/test_gamma.py': 'print("gamma")\n',
    '.claude/scripts/harness_tests.py': 'import machine_slots as _slot_pool\n',
    '.claude/scripts/machine_slots.py': 'X = 1\n',
}
ALPHA_EDIT = {'.claude__tools__alpha.py': 'def a():\n    return 10\n'}


class CatalogCase(MainCheckCase):
    """A battery of four proofs over planted modules (`CATALOG`)."""

    def seed_repo(self):
        super().seed_repo()
        for rel, text in CATALOG.items():
            self.write(rel, text)
        self.commit('planted catalog')
        self.base = self.head()
        self.move_ref(self.remote, 'refs/heads/main', self.base)
        self.git('update-ref', main_check.ORIGIN_MAIN, self.base)
        MainCheckCase.seed_state(self, self.base)

    @staticmethod
    def names(paths):
        return sorted(os.path.basename(p) for p in paths)

    def why_names(self, selection, path):
        self.assertTrue(any(path in why for why in selection['why']), 'no reason names %s: %r' % (path, selection))


class RangeSelection(StageCase, CatalogCase):
    """The land's selection over its range (`harness_tests.range_selection`): the binding `--proofs-for` uses, and
    nothing wider."""

    def select(self, *also):
        return harness_tests.range_selection(str(self.repo), self.base, self.head(), also=also)

    def test_a_range_with_one_changed_module_selects_only_its_bound_proofs(self):
        self.land('alpha', **ALPHA_EDIT)
        sel = self.select()
        self.assertEqual((sel['pass'], self.names(sel['proofs'])), ('range', ['test_alpha.py']), sel)
        self.assertEqual(sel['battery'], 4, sel)

    def test_a_proof_with_an_open_row_joins_the_range_and_one_the_tip_lacks_does_not(self):
        self.land('alpha', **ALPHA_EDIT)
        self.assertEqual(self.names(self.select('test_beta.py', 'test_gone.py')['proofs']), ['test_alpha.py', 'test_beta.py'])

    def test_a_module_no_proof_binds_and_a_record_doc_or_project_path_select_nothing(self):
        self.land('record, doc, project and orphan', **{
            '.claude__outcomes.jsonl': '{}\n', '.claude__readme.md': 'x\n', 'Scripts__Game.cs': 'class G {}\n',
            '.claude__tools__orphan.py': 'def o():\n    return 0\n'})
        sel = self.select()
        self.assertEqual((sel['pass'], sel['proofs']), ('range', []), sel)

    def test_a_runner_module_selects_the_runners_own_proofs(self):
        """A module of the runner's packages is the runner's: the proofs named for the runner run, though none
        names the module itself."""
        self.write('.claude/tests/test_harness_tests_own.py', 'print("own")\n')
        self.commit('the runner proof, outside the range')
        self.base = self.head()
        self.land('runner', **{'.claude/scripts/_proof_runner/authority.py': 'Y = 1\n'})
        sel = self.select()
        self.assertIn('test_harness_tests_own.py', self.names(sel['proofs']), sel)
        self.assertNotIn('test_beta.py', self.names(sel['proofs']), sel)


class RangeClose(StageCase, CatalogCase):
    """The close runs the land's selection, and its record, rows and `--rows` name the pass; the nightly full pass
    (`close --full`) proves the whole tree and the pending range with its owed gate."""

    def printed_rows(self):
        self.publish_state()
        return self.mc('--rows', '--repo', str(self.repo))[1]

    def test_a_range_pass_runs_its_selection_and_its_record_row_and_rows_line_say_range(self):
        self.land('alpha', **ALPHA_EDIT)
        self.plan_close(self.red_record(self.red('test_alpha.py')))
        rc, out = self.whole_run('r1')
        self.assertEqual(self.ran(), ['.claude/tests/test_alpha.py'], out)
        self.assertEqual(self.record('r1', 'close')['pass'], 'range', out)
        state = self.remote_state()
        self.assertEqual((state['checkedTo'], state['run']['pass']), (self.tips[-1], 'range'), out)
        self.assertEqual([(r['name'], r['pass']) for r in self.open_rows()], [('test_alpha.py', 'range')], out)
        self.assertIn('pass=range', self.printed_rows())

    def test_a_range_no_proof_binds_runs_no_pytest_and_moves_checkedTo(self):
        self.land('orphan', **{'.claude__tools__orphan.py': 'def o():\n    return 0\n'})
        rc, out = self.whole_run('r1')
        self.assertEqual((rc, self.__dict__.get('close_cmds', [])), (0, []), out)
        self.assertEqual(self.remote_state()['checkedTo'], self.tips[-1], out)

    def test_a_dispatched_run_proves_the_whole_tree(self):
        self.plan_close('green')
        self.whole_run('r1', '--dispatched', stages=('close',))
        self.assertEqual(self.ran(), [main_check.CLOSE_TESTS], self.last_out)

    def test_the_nightly_full_pass_proves_the_pending_range_and_moves_checkedTo_when_its_gate_passes(self):
        """A full pass proves every proof a land range would, so with the range's owed gate green the nightly
        advances `checkedTo` too: a land run it replaced from the queue leaves nothing unproved."""
        self.land('game', **{'Scripts__Game.cs': 'class G {}\n'})
        self.plan_close(self.red_record(self.red('test_gamma.py')))
        self.plan_gate(self.gate_step('PASS'))
        rc, out = self.whole_run('n1', '--full')
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.ran(), [main_check.CLOSE_TESTS], out)
        state = self.remote_state()
        self.assertEqual(state['checkedTo'], self.tips[-1], 'the nightly proved the pending range: ' + out)
        self.assertEqual((state['full']['checkedTo'], state['full']['run']['id']), (self.tips[-1], 'n1'), out)
        self.assertEqual([(r['name'], r['pass']) for r in self.open_rows()], [('test_gamma.py', 'full')], out)
        self.assertIn('pass=full', self.printed_rows())

    def test_a_nightly_range_that_owes_no_gate_advances_without_a_gate_run(self):
        self.land('harness', **{'.claude__data__x.json': '{}\n'})
        self.plan_close('green')
        rc, out = self.whole_run('n1', '--full')
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.remote_state()['checkedTo'], self.tips[-1], out)

    def test_a_nightly_range_whose_owed_gate_has_no_record_leaves_checkedTo(self):
        self.land('game', **{'Scripts__Game.cs': 'class G {}\n'})
        self.plan_close('green')
        rc, out = self.whole_run('n1', '--full', stages=('close', 'finalize'))
        self.assertEqual(rc, 1, out)
        state = self.remote_state()
        self.assertEqual((state['checkedTo'], state['full']['checkedTo']), (self.base, self.base), out)

    def test_a_nightly_pass_at_a_tip_already_proved_in_full_runs_nothing_and_writes_nothing(self):
        """Every stage the workflow runs (`main_check_full.yml`: close, then gate and finalize under `if: always()`),
        each ending 0: a failed gate step fails the job though finalize ends 0."""
        before = copy.deepcopy(self.state)
        outs = [self.stage(name, 'n1', *(('--full',) if name == 'close' else ())) for name in ('close', 'gate', 'finalize')]
        out = self.last_out = '\n'.join(o[1] for o in outs)
        self.assertEqual([o[0] for o in outs], [0, 0, 0], out)
        self.assertEqual(self.__dict__.get('close_cmds', []), [], out)
        self.assertEqual(self.state, before, out)


class BaseCopyMixin:
    """Plants the baseline lock and the `proof_skip_base_copies` adaptation key the skip selection reads, then lands
    them as `origin/main` so a close's tip carries them."""

    ALL_TRACKED = {
        '.claude/tests/test_alpha.py': 'tracked',
        '.claude/tools/alpha.py': 'tracked',
        '.claude/tools/shared.py': 'tracked',
        '.claude/tests/test_beta.py': 'tracked',
        '.claude/tools/beta.py': 'tracked',
        '.claude/tests/test_gamma.py': 'tracked',
        '.claude/tests/test_main_check_planted.py': 'tracked',
    }

    def plant_base(self, files=None, on=True, never_ship=()):
        """Commit the adaptation key and the baseline lock at the tip, then push both."""
        files = self.ALL_TRACKED if files is None else files
        path = self.repo / ADAPTATION
        doc = json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}
        doc['proof_skip_base_copies'] = on
        self.write(ADAPTATION, json.dumps(doc))
        self.write('.claude/baseline.lock.json', json.dumps({
            'baseline_repo': 'https://example.test/harness.git', 'synced_commit': self.base,
            'never_ship': list(never_ship),
            'files': {rel: ({'status': status} if status else {}) for rel, status in files.items()}}))
        self.commit_as('plant the baseline lock and the skip key')
        self.push()


class BaseCopySelection(BaseCopyMixin, StageCase, CatalogCase):
    """`harness_tests.range_selection` under the `proof_skip_base_copies` key: a changed path the tip's lock tracks
    picks only the proofs the project holds itself, and the rest of its proofs are reported skipped; a path with
    another status or no row picks as usual, and with no lock every path does."""

    def select(self, *also):
        return harness_tests.range_selection(str(self.repo), self.base, self.head(), also=also)

    def picked(self, sel):
        return self.names(sel['proofs']), self.names(sel['skipped'])

    def test_a_tracked_changed_path_picks_no_tracked_proof(self):
        self.plant_base()
        self.land('alpha', **ALPHA_EDIT)
        self.assertEqual(self.picked(self.select()), ([], ['test_alpha.py']))

    def test_a_tracked_changed_path_picks_the_projects_own_proof_of_it(self):
        self.plant_base(dict(self.ALL_TRACKED, **{'.claude/tests/test_alpha.py': 'local'}))
        self.land('alpha', **ALPHA_EDIT)
        self.assertEqual(self.picked(self.select()), (['test_alpha.py'], []))

    def asked(self, *argv):
        """`(exit code, the proofs one `harness_tests.py <argv>` call ran, None when it started no run)`."""
        with patch.object(harness_tests, '_run_proofs', return_value=0) as run, \
                contextlib.redirect_stdout(io.StringIO()):
            code = harness_tests.main(['--repo', str(self.repo), *argv])
        return code, self.names(run.call_args[0][1]) if run.called else None

    def test_own_for_runs_only_the_projects_own_proofs_and_none_is_green(self):
        for status, ran in (('local', ['test_alpha.py']), ('tracked', None)):
            self.plant_base(dict(self.ALL_TRACKED, **{'.claude/tests/test_alpha.py': status}))
            self.assertEqual(self.asked('--own-for', '.claude/tools/alpha.py'), (0, ran), status)

    def test_for_and_own_for_run_together_in_one_pass(self):
        self.plant_base()
        self.assertEqual(self.asked('--for', '.claude/tools/alpha.py', '--own-for', '.claude/tools/beta.py'),
                         (0, ['test_alpha.py']))

    def test_a_local_changed_path_picks_its_proof(self):
        self.plant_base(dict(self.ALL_TRACKED, **{'.claude/tools/alpha.py': 'forked'}))
        self.land('alpha', **ALPHA_EDIT)
        self.assertEqual(self.picked(self.select()), (['test_alpha.py'], []))

    def test_a_changed_path_with_no_row_picks_its_proof(self):
        files = dict(self.ALL_TRACKED)
        del files['.claude/tools/alpha.py']
        self.plant_base(files)
        self.land('alpha', **ALPHA_EDIT)
        self.assertEqual(self.picked(self.select()), (['test_alpha.py'], []))

    def test_an_unparseable_lock_skips_nothing(self):
        self.plant_base()
        self.write('.claude/baseline.lock.json', '{')
        self.land('alpha', **ALPHA_EDIT)
        self.assertEqual(self.picked(self.select()), (['test_alpha.py'], []))

    def test_a_proof_with_an_open_row_runs_though_its_change_is_tracked(self):
        self.plant_base()
        self.land('alpha', **ALPHA_EDIT)
        self.assertEqual(self.picked(self.select('test_alpha.py')), (['test_alpha.py'], []))

    def test_with_the_key_off_the_selection_is_unchanged(self):
        self.plant_base(on=False)
        self.land('alpha', **ALPHA_EDIT)
        sel = main_check.land_selection(str(self.repo), self.base, self.head(), [], False)
        self.assertEqual(self.picked(sel), (['test_alpha.py'], []), sel)


class BaseCopyClose(BaseCopyMixin, StageCase, CatalogCase):
    """`run_close` with the skip key at the tip: a dispatched run, a failed selection and the nightly still prove the
    whole tree."""

    def close_stage(self, run_id='r1', *extra):
        code, out = self.stage('close', run_id, *extra)
        self.last_out = out
        return code, out

    def test_a_dispatched_run_runs_everything_even_with_the_skip_enabled(self):
        self.plant_base(on=True)
        self.land('alpha', **ALPHA_EDIT)
        self.plan_close('green')
        code, out = self.close_stage('r1', '--dispatched')
        self.assertEqual(code, 0, out)
        self.assertEqual(self.ran(), [main_check.CLOSE_TESTS], out)
        self.assertIn('close full', out)

    def test_a_failed_selection_runs_everything_even_with_the_skip_enabled(self):
        self.plant_base(on=True)
        self.land('alpha', **ALPHA_EDIT)
        self.plan_close('green')
        with patch.object(harness_tests, 'range_selection', side_effect=RuntimeError('planted selection fault')):
            code, out = self.close_stage()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.ran(), [main_check.CLOSE_TESTS], out)
        close = self.record('r1', 'close')
        self.assertEqual((close['pass'], close['selection']['proofs']), ('full', None), close['selection'])
        self.assertTrue(any('the range selection failed' in why for why in close['selection']['why']), out)

    def test_the_nightly_runs_everything_even_with_the_skip_enabled(self):
        self.plant_base(on=True)
        self.land('alpha', **ALPHA_EDIT)
        self.plan_close('green')
        code, out = self.close_stage('n1', '--full')
        self.assertEqual(code, 0, out)
        self.assertEqual(self.ran(), [main_check.CLOSE_TESTS], out)
        self.assertIn('close full', out)


class FullStatus(StageCase):
    """`status()` on the full pass: a state no full pass wrote, a full pass stale with commits past it, a stopped one."""

    def health(self, now=None):
        self.publish_state()
        return main_check.status(str(self.repo), now=now)

    def run_rec(self, ago, end=True, stage='finalize'):
        return {'id': 'r0', 'start': iso(ago), 'liveUntil': iso(ago - 3600), 'end': iso(ago - 1) if end else None,
                'stage': stage, 'outcome': 'green', 'detail': None, 'wall': None}

    def test_a_state_no_full_pass_wrote_gives_a_line(self):
        self.seed_state(self.tips[-1], run=self.run_rec(60), full=None)
        self.assertIsNotNone(self.health())

    def test_a_stale_full_pass_with_commits_past_it_names_the_last_tip_it_proved(self):
        self.land('later', **{'.claude__later.md': 'x\n'})
        self.seed_state(self.tips[-1], run=self.run_rec(60),
                        full={'checkedTo': self.base, 'at': iso(main_check.FULL_STALE_S + 60), 'run': None})
        line = self.health()
        self.assertIsNotNone(line)
        self.assertIn(self.base[:8], line)

    def test_a_stale_full_pass_at_the_tip_and_a_recent_one_behind_it_give_nothing(self):
        self.seed_state(self.tips[-1], run=self.run_rec(60),
                        full={'checkedTo': self.tips[-1], 'at': iso(main_check.FULL_STALE_S + 60), 'run': None})
        self.assertIsNone(self.health())
        self.land('later', **{'.claude__later.md': 'x\n'})
        self.seed_state(self.tips[-1], run=self.run_rec(60), full={'checkedTo': self.base, 'at': iso(3600), 'run': None})
        self.assertIsNone(self.health())

    def test_an_unended_full_run_past_its_live_until_names_its_stage(self):
        self.seed_state(self.tips[-1], run=self.run_rec(60),
                        full={'checkedTo': self.base, 'at': iso(60), 'run': self.run_rec(7200, end=False, stage='close')})
        line = self.health()
        self.assertIsNotNone(line)
        self.assertIn('close', line)


def committed_workflow(name):
    """The committed (else staged) text of a workflow, the project's copy first, else the template it installs from."""
    for rev in ('HEAD:./', ':./'):
        for folder in ('.github/workflows/', '.claude/templates/workflows/'):
            if subprocess.run(['git', '-C', str(ROOT), 'cat-file', '-e', rev + folder + name],
                              capture_output=True).returncode == 0:
                return subprocess.run(['git', '-C', str(ROOT), 'show', rev + folder + name], capture_output=True,
                                      text=True, encoding='utf-8', check=True).stdout
    return None


class FullWorkflowFile(unittest.TestCase):
    """The nightly full pass's own workflow: scheduled and by hand, the whole tree's close, the range's gate and
    finalize, and one main-check job at a time with the land's."""
    text = committed_workflow('main_check_full.yml')

    def setUp(self):
        if self.text is None:
            self.fail('no main_check_full.yml is committed or staged')

    def test_it_runs_on_a_schedule_and_by_hand_never_on_a_push(self):
        self.assertRegex(self.text, r"(?m)^\s+- cron: '[^']+'\s*$")
        self.assertIn('workflow_dispatch:', self.text)
        self.assertNotRegex(self.text, r'(?m)^\s+push:')

    def test_it_closes_the_whole_tree_then_gates_and_finalizes(self):
        self.assertEqual(re.findall(r'run: python3 \.claude/scripts/main_check\.py (close|gate|finalize)( --full)? ', self.text),
                         [('close', ' --full'), ('gate', ''), ('finalize', '')])
        steps = re.split(r'\n      - name: ', self.text)[2:]
        self.assertEqual([('if: always()' in step) for step in steps], [False, True, True])

    def test_it_shares_the_land_checks_concurrency_group_and_exports_no_environment(self):
        self.assertIn('group: main-check\n', self.text)
        self.assertIn('cancel-in-progress: false', self.text)
        self.assertNotRegex(self.text, r'(?m)^\s*env:')

    def test_its_job_timeout_covers_every_step(self):
        steps = [int(m) for m in re.findall(r'^        timeout-minutes: (\d+)$', self.text, re.M)]
        self.assertEqual(len(steps), 3)
        self.assertGreaterEqual(main_check.parse_job_minutes(self.text), sum(steps))


class SelectedPasses(unittest.TestCase):
    """A range pass's pytest commands: they name the tests folder once and carry the selection in a targets file, so
    collection does not grow with the selection, and an empty selection runs no pass."""

    def test_a_selection_names_the_tests_folder_once_and_carries_its_proofs_in_a_file(self):
        command, _ = main_check.pytest_pass('folder', '3', ['.claude/tests/test_a.py', '.claude/tests/test_b.py'])
        self.assertEqual(command[-2:], ['--harness-targets=' + main_check.targets_path('folder'), '.claude/tests'])
        self.assertEqual([a for a in command[1:] if a.startswith('@') or a.endswith('.py')], [])

    def test_the_built_pass_asks_the_bridge_about_each_selected_proof_once_and_no_other(self):
        """The command as built, over a planted repository holding this conftest: collection work follows the
        selection, never the selection times the folder."""
        with tempfile.TemporaryDirectory() as tmp:
            repo, run_folder = Path(tmp) / 'repo', Path(tmp) / 'run'
            tests = repo / '.claude' / 'tests'
            tests.mkdir(parents=True)
            run_folder.mkdir()
            shutil.copy(HERE / 'conftest.py', tests / 'conftest.py')
            names = ['test_a.py', 'test_b.py', 'test_c.py', 'test_unselected.py']
            for name in names:
                (tests / name).write_text("if __name__ == '__main__':\n    pass\n", encoding='utf-8', newline='\n')
            proofs = ['.claude/tests/' + name for name in names[:3]]
            Path(main_check.targets_path(str(run_folder))).write_text(
                ''.join(p + '\n' for p in proofs), encoding='utf-8', newline='\n')
            (Path(tmp) / 'count_asks.py').write_text(
                'import os\n'
                'from _proof_runner import attempt\n'
                '_real = attempt.pytest_native\n'
                'def _counted(path):\n'
                "    with open(os.environ['PLANT_ASKS'], 'a', encoding='utf-8') as fh:\n"
                "        print(os.path.basename(str(path)), file=fh)\n"
                '    return _real(path)\n'
                'attempt.pytest_native = _counted\n', encoding='utf-8', newline='\n')
            path = [tmp]
            path += [str(HERE.parent / part) for part in ('scripts', 'tools', 'hooks')]
            asks = Path(tmp) / 'asks.txt'
            env = {k: v for k, v in os.environ.items() if k not in ('HARNESS_PROOF_TIMEOUT_S', 'PYTEST_ADDOPTS')}
            env.update(PYTHONPATH=os.pathsep.join(path), PLANT_ASKS=str(asks))
            command, _ = main_check.pytest_pass(str(run_folder), '0', proofs)
            done = subprocess.run(command + ['--collect-only', '-p', 'count_asks'], cwd=str(repo), env=env,
                                  capture_output=True, text=True, encoding='utf-8', errors='replace')
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            self.assertEqual(sorted(asks.read_text(encoding='utf-8').split()), names[:3])

    def test_no_selection_means_no_pass(self):
        self.assertIsNone(main_check.pytest_pass('folder', '3', []))


CHILD_IO_PRIORITY = r"""
import ctypes, json, sys
nt, k32 = ctypes.WinDLL("ntdll"), ctypes.WinDLL("kernel32")
k32.GetCurrentProcess.restype = ctypes.c_void_p
nt.NtSetInformationProcess.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_void_p, ctypes.c_ulong]
nt.NtQueryInformationProcess.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_void_p, ctypes.c_ulong, ctypes.c_void_p]
me = k32.GetCurrentProcess()
def io():
    v = ctypes.c_ulong(); nt.NtQueryInformationProcess(me, 33, ctypes.byref(v), 4, None); return v.value
low = ctypes.c_ulong(1)
assert nt.NtSetInformationProcess(me, 33, ctypes.byref(low), 4) == 0
before = io()
sys.path.insert(0, sys.argv[1])
import main_check
main_check.main(["--status", "--repo", sys.argv[2]])
print(json.dumps([before, io()]))
"""


@unittest.skipUnless(sys.platform == 'win32', 'the I/O priority is a Windows process attribute')
class IoPriority(StageCase):
    """The check raises a Low I/O priority to Normal, which every stage it starts inherits."""

    def test_a_check_started_at_low_io_priority_runs_at_normal(self):
        # A Low-I/O writer waits whole timer ticks behind its peers; the runner's tasks start at Low.
        out = subprocess.run([sys.executable, '-c', CHILD_IO_PRIORITY, str(SCRIPT.parent), str(ROOT)],
                             capture_output=True, text=True)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(json.loads(out.stdout.strip().splitlines()[-1]), [1, 2])

    def test_a_priority_that_cannot_be_read_or_set_is_recorded_and_stops_nothing(self):
        class Refusing:
            def NtQueryInformationProcess(self, *args):
                return 0xC0000022

        got = main_check.raise_io_priority(Refusing())
        self.assertIsNone(got.get('after'))
        self.assertTrue(got['error'])

    def test_the_close_start_record_keeps_the_priority_it_ran_at(self):
        self.land('first', **{'.claude__notes.md': 'a\n'})
        self.plan_close('green')
        with patch.object(main_check, 'raise_io_priority', lambda: {'before': 1, 'after': 2}):
            rc, out = self.stage('close', 'r1')
        self.assertEqual(self.record('r1', 'start')['ioPriority'], {'before': 1, 'after': 2}, out)


CHILD_CPU_PRIORITY = r"""
import ctypes, json, subprocess, sys
k32 = ctypes.WinDLL("kernel32")
k32.GetCurrentProcess.restype = ctypes.c_void_p
k32.GetPriorityClass.argtypes = [ctypes.c_void_p]
before = k32.GetPriorityClass(k32.GetCurrentProcess())
sys.path.insert(0, sys.argv[1])
import main_check
main_check.main(["--status", "--repo", sys.argv[2]])
read = "import ctypes; k = ctypes.WinDLL('kernel32'); k.GetCurrentProcess.restype = ctypes.c_void_p; " \
       "k.GetPriorityClass.argtypes = [ctypes.c_void_p]; print(k.GetPriorityClass(k.GetCurrentProcess()))"
child = subprocess.run([sys.executable, "-c", read], capture_output=True, text=True)
print(json.dumps([before, int(child.stdout)]))
"""


@unittest.skipUnless(sys.platform == 'win32', 'the priority class is a Windows process attribute')
class CpuPriority(StageCase):
    """The check raises a CPU class below Normal to Normal, which every stage it starts inherits."""

    def child_of(self, flags):
        out = subprocess.run([sys.executable, '-c', CHILD_CPU_PRIORITY, str(SCRIPT.parent), str(ROOT)],
                             capture_output=True, text=True, creationflags=flags)
        self.assertEqual(out.returncode, 0, out.stderr)
        return json.loads(out.stdout.strip().splitlines()[-1])

    def test_a_check_started_below_normal_gives_its_children_normal(self):
        # A scheduled task starts the runner below Normal, where Normal work that fills the cores starves every pass.
        for flags in (subprocess.BELOW_NORMAL_PRIORITY_CLASS, subprocess.IDLE_PRIORITY_CLASS):
            with self.subTest(flags=flags):
                self.assertEqual(self.child_of(flags), [flags, subprocess.NORMAL_PRIORITY_CLASS])

    def test_a_class_at_or_above_normal_is_left_alone(self):
        class Above:
            def GetPriorityClass(self, me):
                return subprocess.ABOVE_NORMAL_PRIORITY_CLASS

            def SetPriorityClass(self, me, value):
                raise AssertionError('a class above Normal is never lowered')

        above = subprocess.ABOVE_NORMAL_PRIORITY_CLASS
        self.assertEqual(main_check.raise_cpu_priority(Above()), {'before': above, 'after': above})

    def test_a_class_that_cannot_be_set_is_recorded_and_stops_nothing(self):
        class Refusing:
            def GetPriorityClass(self, me):
                return subprocess.BELOW_NORMAL_PRIORITY_CLASS

            def SetPriorityClass(self, me, value):
                return 0

        got = main_check.raise_cpu_priority(Refusing())
        self.assertIsNone(got['after'])
        self.assertTrue(got['error'])

    def test_the_close_start_record_keeps_the_class_it_ran_at(self):
        self.land('first', **{'.claude__notes.md': 'a\n'})
        self.plan_close('green')
        planted = {'before': 16384, 'after': 32}
        with patch.object(main_check, 'raise_cpu_priority', lambda: planted):
            rc, out = self.stage('close', 'r1')
        self.assertEqual(self.record('r1', 'start')['cpuPriority'], planted, out)


if __name__ == '__main__':
    from _case_pool import run_sharded
    sys.exit(run_sharded(__file__))
