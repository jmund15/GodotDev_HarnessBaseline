#!/usr/bin/env python3
"""Real launcher proof: wrappers, hook parity, fan-out, refusals and sessionless callers.

Only external capacity/proxy/client seams are planted. The launcher, hooks, state writer,
fan-out inventory and watcher are real. Run with Python; no model request is made.
"""
import contextlib
import io
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import time
import types
import unittest
import uuid
from unittest import mock
from unittest.mock import patch

CLAUDE = Path(__file__).resolve().parents[1]
ROOT = CLAUDE.parent
sys.path[:0] = [str(CLAUDE / 'hooks'), str(CLAUDE / 'tools'), str(CLAUDE / 'tests')]
import _git_fixture
import _hook_call
import _mcp_plant
import _transport_fixture
import sidecar_launch
from _bounded_run import ProcessTree

# The launcher validates its tool profile against the MCP servers the caller's config registers; a runner has none.
_mcp_plant.plant()

BASH = sidecar_launch.git_bash()
LAUNCHER = CLAUDE / 'scripts/codex_proxy_sidecar.sh'
HOOK = CLAUDE / 'hooks/sidecar_dispatch_context.py'
TABLE = CLAUDE / 'hooks/dispatch_table.py'


def posix(path):
    text = str(path).replace('\\', '/')
    return '/' + text[0].lower() + text[2:] if len(text) > 1 and text[1] == ':' else text


class LaunchFixture(unittest.TestCase):
    """The planted registry, HOME, verdict state and launcher environment; `test_dispatch_facts.py` shares it."""
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='launch-registration-')
        self.addCleanup(self.tmp.cleanup)
        self.work = Path(self.tmp.name)
        self.sid = str(uuid.uuid4())
        self.state = self.work / 'state' / (self.sid[:8] + '.json')
        # The dispatch doctrine check is not under test: the ladder is read and the orchestration skill loaded,
        # as a live session records them, for the project dir each case runs with.
        self.state.parent.mkdir(parents=True)
        _hook_call.arm_doctrine(self.sid, self.state.parent, root=str(ROOT))
        _hook_call.arm_doctrine(self.sid, self.state.parent, root=str(self.work), skill=False)
        self.calls = self.work / 'checks.jsonl'
        registry = json.loads((CLAUDE / 'reference/external_models.json').read_text(encoding='utf-8'))
        row = next(row for row in registry['models'] if row.get('transport') == 'codex' and 'fanout' in row.get('roles', []))
        registry['aliasHistory'] = {}
        registry['models'] = [dict(row, alias='fixture-sol', id='fixture-model', version='fixture-model', roles=['fanout'])]
        for transport in registry['transports'].values():
            transport['imageRoute'] = {'state': 'unverified'}
        roster = self.work / 'registry.json'
        roster.write_text(json.dumps(registry), encoding='utf-8')
        self.brief = self.work / 'brief.md'
        self.brief.write_text('Reply READY.\n', encoding='utf-8')
        self.client = self.work / 'stub_claude'
        self.client.write_text('#!/usr/bin/env bash\ncat >/dev/null\nprintf \'%s\\n\' \'{"type":"result","subtype":"success","is_error":false,"result":"READY","session_id":"stub-sid","usage":{"input_tokens":1,"output_tokens":1}}\'\n', encoding='utf-8', newline='\n')
        self.proxy = self.work / 'proxy-stub'
        self.proxy.write_text('#!/usr/bin/env bash\nexit 0\n', encoding='utf-8', newline='\n')
        self.client.chmod(0o755)
        self.proxy.chmod(0o755)
        auth = self.work / '.config/claude-code-proxy/codex/auth.json'
        auth.parent.mkdir(parents=True)
        auth.write_text('{}', encoding='utf-8')
        # Profile resolution refuses a server the config does not define. A POSIX runner reads this HOME's
        # `.claude.json`, so register every server a kind names there; Windows reads the developer's own.
        import tool_profiles
        servers = sorted({name for shape in tool_profiles.load_table()['kinds'].values() for name in shape['mcpServers']})
        (self.work / '.claude.json').write_text(json.dumps({'mcpServers': {name: {'command': 'true'} for name in servers}}),
                                                encoding='utf-8')
        plant = self.work / 'plant'
        plant.mkdir()
        # Every python process the launch starts reads this file, and most need none of it: each patch applies when
        # its module is first imported, so a process that never imports the module pays nothing.
        (plant / 'sitecustomize.py').write_text('''import importlib.abc, importlib.util, io, json, os, sys
sys.path[:0] = [os.environ['PROOF_HOOKS'], os.environ['PROOF_TOOLS']]
reading = {'schemaVersion':1, 'transport':'codex', 'costModel':'plan-quota', 'sourceKind':'live', 'observedAt':'2099-01-01T00:00:00Z', 'status':'available', 'error':None, 'liveFailure':None, 'quota':{'windows':[], 'dispatchBand':'Hot', 'routingBand':'Hot', 'bindingWindow':None, 'credits':{'enabled':False, 'available':False, 'balance':None}}, 'balance':None}
def note(kind):
    with open(os.environ['PROOF_CALLS'], 'a', encoding='utf-8') as fh: fh.write(json.dumps(kind)+'\\n')
def provider_capacity(module):
    module.reading = module.cached = lambda transport, *args, **kwargs: dict(reading, transport=transport)
def _dispatch_checks(module):
    real = module.tier_fit
    def tier(*args, **kwargs):
        note('tier')
        return real(*args, **kwargs)
    module.tier_fit = tier
def _bounded_run(module):
    real = module.run_bounded
    def bounded(args, *rest, **kwargs):
        if '--check' in args: note('preflight')
        return real(args, *rest, **kwargs)
    module.run_bounded = bounded
def subprocess(module):
    real = module.run
    def run(args, *rest, **kwargs):
        if isinstance(args, (list, tuple)) and 'proxy-stub' in str(args[0]):
            answer = 'claude-code-proxy 0.1.36' if '--version' in args else 'fixture-model'
            return module.CompletedProcess(args, 0, answer, '')
        return real(args, *rest, **kwargs)
    module.run = run
def urllib_request(module):
    real = module.urlopen
    def urlopen(url, *args, **kwargs):
        if isinstance(url, str) and '/healthz' in url: return io.BytesIO(b'{"ok":true}')
        return real(url, *args, **kwargs)
    module.urlopen = urlopen
PATCHES = {'provider_capacity': provider_capacity, '_dispatch_checks': _dispatch_checks, '_bounded_run': _bounded_run,
           'subprocess': subprocess, 'urllib.request': urllib_request}
class Patched(importlib.abc.MetaPathFinder):
    busy = set()
    def find_spec(self, name, path=None, target=None):
        if name not in PATCHES or name in self.busy: return None
        self.busy.add(name)
        try: spec = importlib.util.find_spec(name)
        finally: self.busy.discard(name)
        if spec is None or spec.loader is None: return None
        real = spec.loader
        class Loader(importlib.abc.Loader):
            def create_module(self, spec): return real.create_module(spec)
            def exec_module(self, module):
                real.exec_module(module)
                PATCHES[name](module)
            def __getattr__(self, attr): return getattr(real, attr)
        spec.loader = Loader()
        return spec
sys.meta_path.insert(0, Patched())
for loaded in [name for name in PATCHES if name in sys.modules]: PATCHES[loaded](sys.modules[loaded])
''', encoding='utf-8', newline='\n')
        self.env = dict(os.environ, CLAUDE_CODE_SESSION_ID=self.sid,
                        CLAUDE_PROJECT_DIR=str(ROOT), HARNESS_HOOK_STATE_DIR=str(self.state.parent),
                        HOME=posix(self.work), CLAUDE_BIN=posix(self.client), CCP_BIN=posix(self.proxy),
                        CCP_BIN_SCOPE='process', SIDECAR_NO_SHIM='1', CCP_LOG=posix(self.work / 'proxy.log'),
                        SIDECAR_LEDGER_PATH=str(self.work / 'ledger.jsonl'),
                        SIDECAR_EXHAUSTED_DIR=str(self.work / 'exhausted'),
                        LAUNCH_MIN_COMMIT_GIB='0', LAUNCH_MIN_PHYSICAL_GIB='0',
                        HARNESS_MODEL_REGISTRY=str(roster),
                        PROVIDER_CAPACITY_CACHE=_transport_fixture._available_capacity_cache(),
                        PYTHONPATH=os.pathsep.join(([os.environ['HARNESS_READ_RECORDER']] if os.environ.get('HARNESS_READ_LOG') and os.environ.get('HARNESS_READ_RECORDER') else []) + [str(plant)]), PROOF_HOOKS=str(CLAUDE / 'hooks'),
                        PROOF_TOOLS=str(CLAUDE / 'tools'), PROOF_CALLS=str(self.calls),
                        PYTHONIOENCODING='utf-8', HARNESS_SIDECAR_PREFLIGHT='1')
        for key in ('SC_LAUNCHER_DIR', 'SC_SNAPSHOT_OF', 'SIDECAR_DETACHED', 'SIDECAR_LAUNCH_ID', 'SIDECAR_SEAT_LAUNCH_ID', 'SIDECAR_FANOUT_ID'):
            self.env.pop(key, None)

    def run_cmd(self, args, payload=None, env=None):
        proc = run_tree(args, cwd=ROOT, env=env or self.env, input_text=json.dumps(payload) if payload else None,
                        timeout=180)
        self.assertNotIn('Traceback', proc.stderr, proc.stderr)
        return proc

    def argv(self, label='wrapped', model='fixture-sol', shape='scout'):
        return ['-m', model, '-G', shape, *(['-D', 'bare'] if shape == 'arm' else []), '-l', label, '-R',
                str(self.work / (label + '.record.json')).replace('\\', '/'),
                '-f', str(self.brief).replace('\\', '/'), '-d', str(ROOT).replace('\\', '/')]

    def payload(self, command):
        return dict(tool_name='Bash', session_id=self.sid, cwd=str(ROOT), tool_use_id='call-proof',
                    tool_input={'command': command})

    def pending(self):
        return json.loads(self.state.read_text(encoding='utf-8')).get('dispatch_table_pending', []) if self.state.exists() else []

    def counts(self):
        rows = [json.loads(line) for line in self.calls.read_text().splitlines()] if self.calls.exists() else []
        return {kind: rows.count(kind) for kind in ('tier', 'preflight')}

    def wrapper(self, argv):
        wrapper = self.work / 'wrapper.sh'
        wrapper.write_text('bash ' + shlex.join([posix(LAUNCHER), *argv]) + '\n', encoding='utf-8', newline='\n')
        return self.run_cmd([BASH, posix(wrapper)])

    def hook_pretool(self, payload, env=None):
        code, _stdout, stderr, hso = _hook_call.call(HOOK, payload, env=env or self.env, cwd=str(ROOT))
        self.assertEqual(code, 0, stderr)
        self.assertNotIn('Traceback', stderr)
        return hso

    def hook_launcher(self, argv, env=None):
        """`hooks/sidecar_dispatch_context.py --launcher <native launcher> <argv...>` called in process:
        the launcher's Python helper decisions without a bash start per case."""
        import sidecar_dispatch_context as hook
        err = io.StringIO()
        with patch.dict(os.environ, env or self.env, clear=True), \
                contextlib.chdir(str(ROOT)), contextlib.redirect_stderr(err):
            code = hook.launcher_launch(native_launcher(), list(argv))
        return code, err.getvalue()


def native_launcher():
    return str(LAUNCHER).replace('\\', '/')


class Registration(LaunchFixture):
    def test_check_refuses_an_enum_flag_the_launch_refuses(self):
        env = dict(self.env, CLAUDE_PROJECT_DIR=str(self.work))
        for flag, value, word in (('-D', 'standard', 'disclosure tier'),
                                  ('-p', 'yolo', 'permission mode'), ('-Y', 'vibes,tight', 'pin basis'),
                                  ('-Y', 'cell,vague', 'pin basis'), ('-Y', 'cell', 'pin basis'),
                                  ('-Y', ',tight', 'pin basis')):
            proc = self.run_cmd([BASH, posix(LAUNCHER), '--check', '-m', 'fixture-sol', '-e', 'high',
                                 flag, value, '-f', posix(self.brief)], env=env)
            self.assertEqual(proc.returncode, 2, (flag, proc.stdout, proc.stderr))
            self.assertIn(word, proc.stderr)
        ok = self.run_cmd([BASH, posix(LAUNCHER), '--check', '-m', 'fixture-sol', '-e', 'high',
                           '-G', 'scout', '-f', posix(self.brief)], env=env)
        self.assertEqual(ok.returncode, 0, ok.stderr)

    def test_the_launcher_kind_resolver_refuses_an_unknown_kind(self):
        import tool_profiles
        with self.assertRaises(ValueError) as caught:
            tool_profiles.resolve_kind('writer', route='launcher')
        self.assertIn('unknown kind', str(caught.exception))

    def test_wrapper_registers_checks_and_a_reused_record_keeps_the_new_pin(self):
        # -Y <pick>,<spec> records why the pin was chosen; an omitted -Y records null, never a guessed
        # value, and a relaunch on the same record carries the new pin and the new (absent) basis.
        argv = self.argv()
        proc = self.wrapper([*argv, '-e', 'low', '-Y', 'cell,tight'])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        rows = self.pending()
        self.assertEqual(len(rows), 1, rows)
        self.assertEqual(rows[0]['jobs'][0]['label'], 'wrapped')
        self.assertEqual(Path(rows[0]['record']).resolve(), (self.work / 'wrapped.record.json').resolve())
        self.assertEqual(self.counts(), {'tier': 1, 'preflight': 1})
        # A clean DONE is no decision event, so the session watch prints it and stays armed; stop it once printed.
        output = self.work / 'watch.out'
        with output.open('w', encoding='utf-8') as sink:
            watch = subprocess.Popen([sys.executable, str(CLAUDE / 'tools/watch_records.py'), '--session', '--wake'],
                                     cwd=ROOT, env=self.env, stdout=sink, stderr=subprocess.STDOUT)
        try:
            deadline = time.time() + 120
            while time.time() < deadline and watch.poll() is None and 'wrapped' not in output.read_text(encoding='utf-8'):
                time.sleep(0.1)
        finally:
            watch.kill()
            watch.wait()
        self.assertIn('wrapped', output.read_text(encoding='utf-8'))
        record = self.work / 'wrapped.record.json'
        self.assertEqual(json.loads(record.read_text(encoding='utf-8')).get('pinBasis'), 'cell,tight')
        self.assertEqual(self.wrapper([*argv, '-e', 'high']).returncode, 0)
        rows = self.pending()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['jobs'][0]['effort'], 'high')
        self.assertIsNone(json.loads(record.read_text(encoding='utf-8')).get('pinBasis'))
        self.assertEqual(self.counts(), {'tier': 2, 'preflight': 2})

    def test_fanout_one_entry_per_job(self):
        jobs = self.work / 'jobs.json'
        cell = self.work / 'cell'  # the jobs' workdir: a planted repo, so fanout's fingerprint reads no live checkout
        cell.mkdir()
        _git_fixture.init_repo(cell)
        briefs = []
        for label in ('one', 'two'):
            brief = self.work / (label + '.md')
            brief.write_text('Reply READY.\n', encoding='utf-8')
            briefs.append(dict(label=label, alias='fixture-sol', promptFile=str(brief), kind='scout',
                               workdir=str(cell)))
        jobs.write_text(json.dumps(briefs), encoding='utf-8')
        out = self.work / 'fanout'
        command = shlex.join(['python3', str(CLAUDE / 'tools/sidecar_fanout.py').replace('\\', '/'),
                             str(jobs).replace('\\', '/'), '--out-dir', str(out).replace('\\', '/')])
        payload = self.payload(command)
        self.run_cmd([sys.executable, str(HOOK)], payload)
        proc = self.run_cmd([sys.executable, str(CLAUDE / 'tools/sidecar_fanout.py'), str(jobs), '--out-dir', str(out)])
        # A failed job's stderr file is in the temp root the cleanup removes, so the failure message carries it.
        errs = ''.join('\n--- %s\n%s' % (f.name, f.read_text(encoding='utf-8', errors='replace')[-4000:])
                       for f in sorted(out.glob('*.err')) if proc.returncode)
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout + errs)
        self.run_cmd([sys.executable, str(TABLE), '--launch'], payload)
        self.assertEqual(sorted(row['jobs'][0]['label'] for row in self.pending()), ['one', 'two'])
        self.assertEqual(self.counts(), {'tier': 2, 'preflight': 2}, self.state.read_text())

    def test_wrapper_refusal_uses_hook_reason(self):
        argv = self.argv('refused', 'fixture-sol', 'author')
        payload = self.payload('bash ' + shlex.join([str(LAUNCHER).replace('\\', '/'), *argv]))
        reason = self.hook_pretool(payload)['permissionDecisionReason']
        proc = self.wrapper(argv)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn(reason, proc.stderr)
        self.assertEqual(self.pending(), [])
        self.assertFalse((self.work / 'refused.record.json').exists())

    def test_session_launch_without_identity_refuses(self):
        argv = self.argv()
        for flag in ('-l', '-R'):
            index = argv.index(flag)
            del argv[index:index + 2]
        code, stderr = self.hook_launcher(argv)
        self.assertEqual(code, 2, stderr)
        self.assertIn('literal -R and -l', stderr)
        self.assertEqual(self.pending(), [])

    def test_no_session_runs_untracked_with_note(self):
        import sidecar_dispatch_context as hook
        env = dict(self.env)
        env.pop('CLAUDE_CODE_SESSION_ID')
        calls = []
        real_bounded = hook.run_bounded

        def bounded(args, *rest, **kwargs):
            if '--check' in args:
                calls.append('preflight')
                return types.SimpleNamespace(returncode=0, stdout='OK\n', stderr='')
            return real_bounded(args, *rest, **kwargs)

        real_tier = hook._dispatch_checks.tier_fit

        def tier(*args, **kwargs):
            calls.append('tier')
            return real_tier(*args, **kwargs)

        err = io.StringIO()
        with patch.dict(os.environ, env, clear=True), contextlib.chdir(str(ROOT)), \
                patch.object(hook, 'run_bounded', bounded), \
                patch.object(hook._dispatch_checks, 'tier_fit', tier), \
                contextlib.redirect_stderr(err):
            code = hook.launcher_launch(native_launcher(), self.argv('untracked'))
        self.assertEqual(code, 0, err.getvalue())
        self.assertEqual(self.pending(), [])
        self.assertIn('CLAUDE_CODE_SESSION_ID', err.getvalue())
        self.assertIn('not tracked', err.getvalue())
        self.assertEqual({kind: calls.count(kind) for kind in ('tier', 'preflight')},
                         {'tier': 1, 'preflight': 1})

    def test_direct_hook_launch_registers_once_checks_once_and_records_the_call_its_intent_names(self):
        # X1 S2 U6 / D3: the hook writes the intent at the record path, and the launch claims it (an atomic rename to
        # `.claimed`), so the journal's rows carry the call a direct launch lost before the intent existed. The same
        # real launch is X1 S2 U2's journal: a started row at claim and an ended row with its exit code.
        argv = self.argv('direct')
        payload = self.payload('bash ' + shlex.join([str(LAUNCHER).replace('\\', '/'), *argv]))
        before = self.run_cmd([sys.executable, str(HOOK)], payload)
        # an admitted launch carries no advisory, so the hook may print nothing at all
        decision = (json.loads(before.stdout)['hookSpecificOutput'] if before.stdout.strip() else {}).get('permissionDecision')
        self.assertNotEqual(decision, 'deny', before.stdout)
        record = self.work / 'direct.record.json'
        intent = Path(str(record) + '.launch-intent-call-proof.json')
        self.assertTrue(intent.exists(), sorted(p.name for p in self.work.iterdir()))
        intent_row = json.loads(intent.read_text(encoding='utf-8'))
        self.assertEqual((intent_row.get('call'), intent_row.get('session')), ('call-proof', self.sid), intent_row)
        proc = self.run_cmd([BASH, posix(LAUNCHER), *argv])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        journal = Path(str(record) + '.journal.jsonl')
        rows = [json.loads(line) for line in journal.read_text(encoding='utf-8').splitlines()]
        started = next(row for row in rows if row['event'] == 'started')
        for key in ('ts', 'launchId', 'pid', 'session', 'label', 'record', 'call'):
            self.assertIn(key, started, started)
        self.assertEqual((started['call'], started['label']), ('call-proof', 'direct'), rows)
        self.assertEqual((rows[-1]['event'], rows[-1]['code'], rows[-1]['call']), ('ended', 0, 'call-proof'), rows)
        self.assertEqual(Path(str(record) + '.exit').read_text().strip(), '0')
        self.assertFalse(intent.exists(), 'the intent was not claimed')
        self.assertTrue(Path(str(intent) + '.claimed').exists())
        code, _stdout, stderr, _output = _hook_call.call(TABLE, payload, env=self.env, cwd=str(ROOT),
                                                         argv=('--launch',))
        self.assertEqual(code, 0, stderr)
        self.assertEqual(len(self.pending()), 1)
        self.assertEqual(self.counts(), {'tier': 1, 'preflight': 1})


def run_tree(args, *, cwd, env, timeout, input_text=None):
    """`subprocess.run` with the command's whole process tree ended at the bound: `run` kills only the parent, so a
    child holding the output pipe keeps `run` waiting and keeps writing into the fixture. Output goes to temp files
    for the same reason. Raises `TimeoutExpired` at the bound."""
    with tempfile.TemporaryFile() as stdin, tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        stdin.write((input_text or '').encode('utf-8'))
        stdin.seek(0)
        proc = subprocess.Popen(args, cwd=cwd, env=env, stdin=stdin, stdout=out, stderr=err,
                                start_new_session=(os.name != 'nt'))
        tree = ProcessTree(proc)
        try:
            returncode = proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            returncode = None
        finally:
            tree.end()
        texts = []
        for fh in (out, err):
            fh.seek(0)
            texts.append(fh.read().decode('utf-8', 'replace'))
    if returncode is None:
        raise subprocess.TimeoutExpired(args, timeout, texts[0], texts[1])
    return subprocess.CompletedProcess(args, returncode, *texts)


class RunCmd(unittest.TestCase):
    """`run_cmd`'s bound: a command past it ends with every process it started, so none keeps writing into the
    fixture the case removes next (WinError 145 on Windows)."""

    def test_a_timeout_ends_the_commands_children_and_raises_timeout_expired(self):
        with tempfile.TemporaryDirectory(prefix='run_cmd_', ignore_cleanup_errors=True) as tmp:
            beat = Path(tmp) / 'beat.txt'
            # The child leaves its pid before it starts writing, and the parent waits for that pid before it holds,
            # so the bound always meets a writing child.
            child = '\n'.join(['import os, sys, time', 'open(sys.argv[1] + ".tmp", "w").write(str(os.getpid()))',
                               'os.replace(sys.argv[1] + ".tmp", sys.argv[1] + ".pid")', 'while True:',
                               '    open(sys.argv[1], "a").write("x")', '    time.sleep(0.1)'])
            parent = '\n'.join(['import os, subprocess, sys, time',
                                'subprocess.Popen([sys.executable, "-c", sys.argv[2], sys.argv[1]])',
                                'while not os.path.exists(sys.argv[1] + ".pid"):', '    time.sleep(0.05)',
                                'time.sleep(120)'])
            with self.assertRaises(subprocess.TimeoutExpired):
                run_tree([sys.executable, '-c', parent, str(beat), child], cwd=tmp, env=dict(os.environ), timeout=5)
            pid_file = Path(str(beat) + '.pid')
            self.assertTrue(pid_file.exists(), 'the child started before the bound')
            from test_bounded_run import _alive
            pid = int(pid_file.read_text())
            for _ in range(100):
                if not _alive(pid):
                    break
                time.sleep(0.1)
            self.assertFalse(_alive(pid), 'the bound ended the command, not its children: the child kept running')

    def test_a_command_inside_its_bound_returns_its_exit_and_both_streams(self):
        code = 'import sys; print(sys.stdin.read().upper()); print("e", file=sys.stderr); sys.exit(3)'
        proc = run_tree([sys.executable, '-c', code], cwd=os.getcwd(), env=dict(os.environ), timeout=60, input_text='ab')
        self.assertEqual((proc.returncode, proc.stdout.strip(), proc.stderr.strip()), (3, 'AB', 'e'))


def main():
    """Every case, or this shard's share when the pool selected one. Its launches each spend seconds on Python
    starts, so its `proof_shards` row gives the halves their own lane."""
    from _case_pool import run_cases, unittest_cases
    return run_cases(unittest_cases(Registration, RunCmd))


if __name__ == '__main__':
    sys.exit(main())
