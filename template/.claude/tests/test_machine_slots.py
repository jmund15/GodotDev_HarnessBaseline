"""The shared work budget: admission, loans, dead owners and caller wiring."""
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
TOOLS = ROOT / '.claude/tools'
sys.path.insert(0, str(TOOLS))
sys.path.insert(0, str(ROOT / '.claude/scripts'))
import machine_slots as slots


class MachineSlots(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='machine_slots_')
        self.addCleanup(self.tmp.cleanup)
        self.folder = str(Path(self.tmp.name) / 'pool')
        env = {'HARNESS_SLOT_DIR': self.folder, 'HARNESS_MACHINE_SLOTS': '2'}
        self.env = patch.dict(os.environ, env)
        self.env.start()
        self.addCleanup(self.env.stop)
        for name in ('HARNESS_SLOT_BUDGET', 'HARNESS_MACHINE_ROOT', slots.WAIT_TAG_ENV, 'CLAUDE_PID',
                     'CLAUDE_CODE_SIDECAR_LABEL', 'SC_LABEL'):
            old = os.environ.pop(name, None)
            self.addCleanup(lambda n=name, v=old: os.environ.__setitem__(n, v) if v is not None else os.environ.pop(n, None))

    def test_a_take_survives_an_unavailable_checkout(self):
        with patch.object(slots.os, 'getcwd', side_effect=FileNotFoundError):
            held = slots.take()
        try:
            self.assertEqual(len(held), 1)
            note = json.loads(Path(held[0].path).read_text(encoding='utf-8'))
            self.assertEqual(note['pid'], os.getpid())
            self.assertEqual(note['checkout'], '')
        finally:
            slots.release_all(held)

    def test_a_lane_gets_its_share_of_the_cores(self):
        with patch.object(slots.os, 'cpu_count', return_value=24):
            self.assertEqual(slots.lane_cores(1, 4), 6)
            self.assertEqual(slots.lane_cores(2, 4), 12)
            self.assertEqual(slots.lane_cores(4, 4), 24)
            self.assertEqual(slots.lane_cores(1, 0), 24, 'a zero width must not divide by zero')
        with patch.object(slots.os, 'cpu_count', return_value=2):
            self.assertEqual(slots.lane_cores(1, 4), 1, 'a share never drops below one core')
        with patch.object(slots.os, 'cpu_count', return_value=None):
            self.assertEqual(slots.lane_cores(1, 4), 1, 'an unknown core count gives one core')

    def test_the_share_splits_over_the_busy_lanes_not_the_idle_ones(self):
        with patch.object(slots.os, 'cpu_count', return_value=24):
            self.assertEqual(slots.lane_cores(1, 12, busy=1), 24, 'a lone lane in an idle pool takes every core')
            self.assertEqual(slots.lane_cores(1, 12, busy=4), 6)
            self.assertEqual(slots.lane_cores(1, 12, busy=12), 2, 'a full pool keeps the even split')
            self.assertEqual(slots.lane_cores(2, 12, busy=1), 24, 'busy never counts fewer lanes than the caller holds')

    def _run_cores(self):
        out = subprocess.run([sys.executable, str(TOOLS / 'machine_slots.py'), 'run', '--count', '2', '--',
                              sys.executable, '-c', 'import os; print(os.environ.get("HARNESS_LANE_CORES"))'],
                             capture_output=True, text=True)
        self.assertEqual(out.returncode, 0, out.stderr)
        return int(out.stdout.strip())

    def test_run_tells_its_command_the_share_of_the_busy_pool(self):
        os.environ['HARNESS_MACHINE_SLOTS'] = '4'
        cores = os.cpu_count() or 1
        self.assertEqual(self._run_cores(), cores, 'alone in the pool, the run gets every core')
        other = slots.take(False)
        try:
            self.assertEqual(self._run_cores(), max(1, cores * 2 // 3), 'beside one held lane, two of three busy')
        finally:
            slots.release_all(other)

    def test_a_pytest_command_is_capped_to_the_lanes_granted(self):
        for command in (['python', '-m', 'pytest', '-q', '-n', '8', '.claude/tests'],
                        ['pytest', '--numprocesses', '8', '.claude/tests'],
                        ['pytest', '--numprocesses=8', '.claude/tests'],
                        ['pytest', '-n8', '.claude/tests']):
            with self.subTest(command):
                self.assertEqual(slots.pytest_workers(command), 8)
                self.assertEqual(slots.pytest_workers(slots.with_workers(command, 4)), 4)
        with patch.dict(os.environ, {'PYTEST_XDIST_AUTO_NUM_WORKERS': '8'}):
            auto = ['pytest', '-n', 'auto', '.claude/tests']
            self.assertEqual(slots.pytest_workers(slots.with_workers(auto, 4)), 4)
        asked = ['pytest', '-n', '4', '.claude/tests']
        self.assertEqual(slots.with_workers(asked, 4), asked, 'a command within its lanes is unchanged')
        self.assertEqual(slots.with_workers(['echo', '-n', '8'], 4), ['echo', '-n', '8'], 'a non-pytest command is unchanged')

    def test_a_wide_run_hands_its_pytest_command_the_lanes_granted(self):
        os.environ['HARNESS_MACHINE_SLOTS'] = '4'
        captured = {}

        def spawn(command, env=None):
            captured['command'] = command
            return 0

        argv = [str(TOOLS / 'machine_slots.py'), 'run', '--', sys.executable, '-m', 'pytest', '-q', '-n', '5',
                '.claude/tests']
        with patch.object(slots, '_spawn', spawn), patch.object(sys, 'argv', argv):
            self.assertEqual(slots.main(), 0)
        self.assertEqual(slots.pytest_workers(captured['command']), 4, captured['command'])

    def _wait_for_lock(self, deadline=10):
        """The first lane lock a spawned holder writes, as (path, its parsed note)."""
        end = time.time() + deadline
        while time.time() < end:
            for entry in sorted(os.listdir(self.folder)) if os.path.isdir(self.folder) else []:
                if entry.startswith('slot-') and entry.endswith('.lock'):
                    path = Path(self.folder) / entry
                    try:
                        text = path.read_text(encoding='utf-8')
                        return path, json.loads(text)
                    except (OSError, ValueError):
                        continue
            time.sleep(.05)
        self.fail('a holder never wrote its lane')

    def test_a_held_lane_names_its_holder_and_the_queued_notice_repeats_it(self):
        # A queued proof used to read a bare pid, which named nothing once the holder was gone.
        env = dict(os.environ, HARNESS_SLOT_DIR=self.folder, HARNESS_MACHINE_SLOTS='2')
        child = subprocess.Popen([sys.executable, str(TOOLS / 'machine_slots.py'), 'broker', '--count', '1'],
                                 env=env, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            _path, note = self._wait_for_lock()
            self.assertEqual(note['pid'], child.pid)
            self.assertIn('machine_slots.py', note['command'])
            self.assertTrue(note['checkout'])
            named = slots._holders(self.folder, [])
            self.assertIn('held by pid %d' % child.pid, named)
            self.assertIn('machine_slots.py', named)
        finally:
            child.stdin.close()
            child.wait()

    def test_a_brokered_lane_names_the_work_it_holds_for(self):
        # The Windows broker wrote its own command, so a test-suite or WSL lane's lock named `machine_slots.py broker`,
        # never the work: the notice could not say what held the machine.
        env = dict(os.environ, HARNESS_SLOT_DIR=self.folder, HARNESS_MACHINE_SLOTS='1')
        note = json.dumps({'pid': 999999, 'command': 'RuntimeSlots gate -Repo ExampleRepo',
                           'checkout': 'C:/repo'})
        broker = subprocess.Popen([sys.executable, str(TOOLS / 'machine_slots.py'), 'broker', '--folder',
                                   self.folder, '--width', '1', '--count', '1', '--holder', note],
                                  env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, text=True)
        try:
            self.assertEqual(json.loads(broker.stdout.readline()).get('held'), 1)
            written = json.loads((Path(self.folder) / 'slot-0.lock').read_text(encoding='utf-8'))
            self.assertEqual(written['command'], 'RuntimeSlots gate -Repo ExampleRepo')
            self.assertEqual(written['checkout'], 'C:/repo')
            self.assertEqual(str(written['pid']), str(broker.pid), 'the lane belongs to the broker process')
            self.assertEqual(written.get('caller_pid'), '999999')
            notice = io.StringIO()
            with patch.object(slots, 'NOTICE_AFTER', 0.2), contextlib.redirect_stderr(notice), \
                    patch.dict(os.environ, {'HARNESS_SLOT_DIR': self.folder, 'HARNESS_MACHINE_SLOTS': '1'}):
                self.assertIsNone(slots.take(notice=True, deadline=time.time() + 0.6))
            self.assertIn('held by pid %d' % broker.pid, notice.getvalue())
            self.assertIn('RuntimeSlots gate -Repo ExampleRepo', notice.getvalue())
        finally:
            broker.stdin.close()
            broker.wait()
            broker.stdout.close()
            broker.stderr.close()

    def test_a_lock_a_bare_pid_wrote_still_names_its_holder(self):
        # A lock an older runner HOLDS carries the pid alone; the notice still prints it. The holder must be live:
        # a lock file no process holds is reclaimed by the probe, so naming its note would name a holder that is gone.
        os.makedirs(self.folder, exist_ok=True)
        held = slots._file_lock.acquire(str(Path(self.folder) / 'slot-1.lock'), 0, '424242')
        self.assertIsNotNone(held, 'the fixture holds the lock it writes')
        try:
            self.assertEqual(slots._holders(self.folder, []), '; held by pid 424242 (1)')
        finally:
            slots._file_lock.release(held)

    def _run_named(self, *argv):
        bin_dir = Path(self.tmp.name) / 'bin'
        bin_dir.mkdir(exist_ok=True)
        (bin_dir / 'tool.cmd').write_text('@echo off\r\necho [%1]\r\n', encoding='utf-8')
        env = dict(os.environ, PATH=str(bin_dir), HOME=self.tmp.name, USERPROFILE=self.tmp.name)
        return subprocess.run([sys.executable, str(TOOLS / 'machine_slots.py'), 'run', '--', *argv],
                              capture_output=True, text=True, env=env)

    @unittest.skipUnless(os.name == 'nt', 'CreateProcess applies no PATHEXT only on Windows')
    def test_run_finds_a_cmd_tool_by_its_bare_name(self):
        out = self._run_named('tool', 'a b')
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn('a b', out.stdout)

    @unittest.skipUnless(os.name == 'nt', 'cmd.exe parses a .cmd tool\'s arguments')
    def test_run_refuses_a_cmd_argument_cmd_exe_would_reparse(self):
        out = self._run_named('tool', 'x"&echo INJECTED')
        self.assertEqual(out.returncode, 2)
        self.assertNotIn('INJECTED', out.stdout)
        self.assertNotIn('Traceback', out.stderr)

    def test_run_names_a_missing_command_and_exits_2(self):
        out = self._run_named('no_such_tool_xyz')
        self.assertEqual(out.returncode, 2)
        self.assertIn('no_such_tool_xyz', out.stderr)
        self.assertNotIn('Traceback', out.stderr)

    def test_run_reports_a_command_the_os_refuses_to_spawn_and_exits_2(self):
        # A path with a separator resolves without a PATH lookup, so a file the OS will not execute reaches the
        # spawn: that OSError is a named failure with the run path's exit 2, never a traceback.
        bad = Path(self.tmp.name) / 'not-a-program.txt'
        bad.write_text('plain text', encoding='utf-8')
        env = dict(os.environ, HARNESS_SLOT_DIR=self.folder, HARNESS_MACHINE_SLOTS='2')
        env.pop('HARNESS_SLOT_BUDGET', None)
        out = subprocess.run([sys.executable, str(TOOLS / 'machine_slots.py'), 'run', '--', str(bad)],
                             capture_output=True, text=True, env=env)
        self.assertEqual(out.returncode, 2, out.stdout + out.stderr)
        self.assertIn('not-a-program.txt', out.stderr)
        self.assertNotIn('Traceback', out.stderr)

    def _run_in_a_full_pool(self, *argv, env=None):
        """`run ARGV` while every lane of the pool is held, with a deadline so a run that queues comes back as 2."""
        held = slots.take(True)
        try:
            return subprocess.run([sys.executable, str(TOOLS / 'machine_slots.py'), 'run', '--deadline',
                                   str(time.time() + 1), *argv], capture_output=True, text=True,
                                  cwd=self.tmp.name, env=dict(os.environ, **(env or {})))
        finally:
            slots.release_all(held)

    def _lease_count(self):
        path = Path(self.folder, 'leases.jsonl')
        return len(path.read_text(encoding='utf-8').splitlines()) if path.exists() else 0

    def test_a_one_process_run_starts_at_once_in_a_full_pool_and_takes_no_slot(self):
        script = Path(self.tmp.name) / 'test_one.py'
        script.write_text('import os; print(os.environ.get("HARNESS_SLOT_BUDGET"))\n', encoding='utf-8')
        pytest_run = [sys.executable, '-m', 'pytest', '-q', '-p', 'no:cacheprovider', '--rootdir', self.tmp.name]
        proof = Path(self.tmp.name) / 'test_pass.py'
        proof.write_text('def test_runs():\n    pass\n', encoding='utf-8')
        cases = {'a script': ['--', sys.executable, str(script)],
                 'pytest without workers': ['--', *pytest_run, str(proof)],
                 'pytest with one worker': ['--', *pytest_run, '-n', '1', str(proof)],
                 'a count of one': ['--count', '1', '--', sys.executable, str(script)]}
        for name, argv in cases.items():
            with self.subTest(name):
                before = self._lease_count()
                out = self._run_in_a_full_pool(*argv)
                self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
                self.assertEqual(self._lease_count(), before + 2, 'only the holder of the full pool left rows')
        out = self._run_in_a_full_pool('--', sys.executable, str(script))
        self.assertEqual(out.stdout.strip(), 'None', 'it holds nothing, so it loans nothing to what it starts')

    def test_a_dispatched_jobs_one_process_run_is_never_owed(self):
        out = self._run_in_a_full_pool('--', sys.executable, '-c', 'print(1)',
                                       env={'CLAUDE_CODE_SIDECAR': 'anthropic', 'CLAUDE_CODE_SIDECAR_KIND': 'author'})
        self.assertEqual((out.returncode, out.stdout.strip()), (0, '1'), out.stderr)

    def test_one_heavy_run_starts_at_once_while_a_wide_take_waits_at_the_head(self):
        """A browser run asks the broker with no count: it is one run, so a wide take that collects every free lane
        never holds it back."""
        held = slots.take()
        tool = str(TOOLS / 'machine_slots.py')
        wide = subprocess.Popen([sys.executable, tool, 'run', '--count', 'every', '--', sys.executable, '-c', 'pass'],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        run = None
        try:
            queue = Path(self.folder, 'queue')
            end = time.time() + 60
            while not (queue.is_dir() and any(name.endswith('.lock') for name in os.listdir(queue))):
                self.assertLess(time.time(), end, 'the wide take never queued')
                time.sleep(.05)
            run = subprocess.run([sys.executable, tool, 'broker', '--deadline', str(time.time() + 2)],
                                 stdin=subprocess.DEVNULL, capture_output=True, text=True)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            self.assertEqual(json.loads(run.stdout), {'held': 0, 'cores': max(1, os.cpu_count() // 2)},
                             'its workers get the share a lane beside the held one would')
        finally:
            slots.release_all(held)
            wide.wait()

    def test_a_run_with_several_processes_or_the_whole_machine_waits_in_a_full_pool(self):
        for flags in (['--count', '2'], ['--count', 'every'], ['--exclusive']):
            with self.subTest(flags):
                out = self._run_in_a_full_pool(*flags, '--', sys.executable, '-c', 'print(1)')
                self.assertEqual((out.returncode, out.stdout.count('1\n')), (2, 0), out.stdout + out.stderr)

    def _run_pytest(self, proof, *args, deadline=1.0, timeout=None):
        return subprocess.run([sys.executable, str(TOOLS / 'machine_slots.py'), 'run', '--deadline',
                               str(time.time() + deadline), '--', sys.executable, '-m', 'pytest', '-q',
                               '-p', 'no:cacheprovider', '--rootdir', self.tmp.name, *args, str(proof)],
                              capture_output=True, text=True, timeout=timeout, cwd=self.tmp.name)

    def test_the_pytest_charge_is_the_xdist_worker_count(self):
        python = [sys.executable, '-m', 'pytest']
        with patch.object(slots.os, 'cpu_count', return_value=24), patch.dict(os.environ):
            os.environ.pop('PYTEST_ADDOPTS', None)
            os.environ.pop('PYTEST_XDIST_AUTO_NUM_WORKERS', None)
            cases = [
                (python + ['-n', '4', 'tests'], 4), (python + ['-n4'], 4), (python + ['--numprocesses=3'], 3),
                (python + ['--numprocesses', '3'], 3), (['pytest.exe', '-n', '5'], 5), (python + ['-q'], 1),
                (python + ['-n', '0'], 1), (python + ['-n', 'auto'], 24), (python + ['-n', 'logical'], 24),
                (python + ['-n', '2', '-n', '6'], 6), (python + ['-n', '4', '-p', 'no:xdist'], 1),
                (python + ['-n', 'many'], 24),
                ([sys.executable, '-c', 'print(1)', '-n', '4'], None), ([sys.executable, 'test_x.py', '-n', '4'], None),
                ([sys.executable, '-m', 'unittest', '-n', '4'], None),
            ]
            for command, want in cases:
                with self.subTest(command=command[1:]):
                    self.assertEqual(slots.pytest_workers(command), want)
            os.environ['PYTEST_XDIST_AUTO_NUM_WORKERS'] = '7'
            self.assertEqual(slots.pytest_workers(python + ['-n', 'auto']), 7, 'xdist reads this before the cores')
            os.environ['PYTEST_ADDOPTS'] = '-n 3'
            self.assertEqual(slots.pytest_workers(python), 3, 'pytest prepends PYTEST_ADDOPTS to the command line')
            self.assertEqual(slots.pytest_workers(python + ['-n', '2']), 2, 'the command line wins over the env')

    def test_an_xdist_run_queues_behind_an_exclusive_hold_while_a_one_process_run_starts(self):
        os.environ['HARNESS_MACHINE_SLOTS'] = '6'
        proof = Path(self.tmp.name) / 'test_wide.py'
        proof.write_text('def test_runs():\n    pass\n', encoding='utf-8')
        held = slots.take(True)
        try:
            wide = self._run_pytest(proof, '-n', '4')
            small = subprocess.run([sys.executable, str(TOOLS / 'machine_slots.py'), 'run', '--deadline',
                                    str(time.time() + 1), '--', sys.executable, '-c', 'print(1)'],
                                   capture_output=True, text=True)
        finally:
            slots.release_all(held)
        self.assertEqual(wide.returncode, 2, 'a 4-worker run must wait for the exclusive hold: ' + wide.stdout + wide.stderr)
        self.assertEqual(small.returncode, 0, 'one process takes no lane: ' + small.stdout + small.stderr)

    @unittest.skipUnless(importlib.util.find_spec('xdist'), 'pytest-xdist is not installed')
    def test_a_proof_inside_a_charged_pytest_run_inherits_the_loan_and_never_waits(self):
        # The run holds both general lanes of a 3-lane pool; a take or a nested run inside it must not queue for them.
        os.environ['HARNESS_MACHINE_SLOTS'] = '3'
        proof = Path(self.tmp.name) / 'test_nested.py'
        proof.write_text(
            'import os, subprocess, sys, time\n'
            'sys.path.insert(0, %r)\n'
            'import machine_slots as slots\n\n'
            'def test_nested():\n'
            '    assert os.environ.get("HARNESS_SLOT_BUDGET") == "1"\n'
            '    assert slots.take(deadline=time.time() + 5) == []\n'
            '    assert slots.take(False, 2, deadline=time.time(), inherit=False) is None, "the run holds its lanes"\n'
            '    done = subprocess.run([sys.executable, %r, "run", "--deadline", str(time.time() + 5), "--",\n'
            '                           sys.executable, "-c", "print(1)"], timeout=60)\n'
            '    assert done.returncode == 0\n' % (str(TOOLS), str(TOOLS / 'machine_slots.py')), encoding='utf-8')
        out = self._run_pytest(proof, '-n', '2', deadline=10)
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)

    def test_a_whole_machine_hold_takes_every_lane_and_admits_no_other_take(self):
        # A run that must have the machine to itself (a planted load, a timed gate): any take beside it loads it.
        os.environ['HARNESS_MACHINE_SLOTS'] = '4'
        for name, ask in (('exclusive', dict(exclusive=True)), ('every', dict(count='every'))):
            with self.subTest(name):
                held = slots.take(**ask)
                try:
                    self.assertEqual(len(held), 4)
                    self.assertIsNone(slots.take(deadline=time.time()))
                finally:
                    slots.release_all(held)

    def test_a_wide_take_gets_every_lane_it_asks_and_the_next_take_waits(self):
        os.environ['HARNESS_MACHINE_SLOTS'] = '12'
        held = slots.take(False, 12)
        try:
            self.assertEqual(len(held), 12)
            self.assertIsNone(slots.take(deadline=time.time()))
        finally:
            slots.release_all(held)

    def test_a_pytest_run_starts_on_half_its_lanes_and_other_wide_runs_wait_for_all(self):
        os.environ['HARNESS_MACHINE_SLOTS'] = '4'
        pytest_run = ['--', sys.executable, '-m', 'pytest', '-q', '-n', '4', '.claude/tests']
        counted = ['--count', '4', '--', sys.executable, '-c', 'pass']

        def granted(argv, others):
            """The worker count `run` starts `argv` with beside `others` held lanes, None when it is still queued."""
            seen = []
            held = slots.take(False, others)
            try:
                with patch.object(slots, '_spawn', lambda command, env=None: seen.append(command) or 0), \
                        patch.object(sys, 'argv', ['machine_slots.py', 'run', '--deadline', str(time.time())] + argv):
                    slots.main()
            finally:
                slots.release_all(held)
            return (slots.pytest_workers(seen[0]) or 4) if seen else None

        self.assertEqual(granted(pytest_run, 1), 3)
        self.assertEqual(granted(pytest_run, 2), 2)
        self.assertIsNone(granted(pytest_run, 3))
        self.assertIsNone(granted(counted, 1))

    def test_a_pytest_run_past_its_alone_time_runs_in_one_process_and_leaves_the_queue(self):
        os.environ['HARNESS_MACHINE_SLOTS'] = '4'
        argv = ['machine_slots.py', 'run', '--alone-after', '0.5', '--', sys.executable, '-m', 'pytest', '-q', '-n', '4']
        for inside_a_job, free in ((False, 0), (True, 0), (False, 4)):
            with self.subTest(inside_a_job=inside_a_job, free=free):
                seen = []
                held = slots.take(False, 4 - free) if free < 4 else []
                try:
                    with patch.object(slots, '_spawn', lambda command, env=None: seen.append((command, env)) or 0), \
                            patch.object(slots, 'job_deadline', lambda: time.time() + 60 if inside_a_job else None), \
                            patch.object(sys, 'argv', argv):
                        self.assertEqual(slots.main(), 0)
                finally:
                    slots.release_all(held)
                (command, env), = seen
                self.assertEqual(slots.pytest_workers(command), free or 1)
                self.assertEqual(env is None, not free, 'a run that holds no lane loans none')
                self.assertEqual(slots.busy_lanes(slots.slot_dir(), 4, []), 0)

    def test_a_tag_added_inside_a_tagged_run_leaves_both_callers_seeing_the_wait(self):
        os.environ['HARNESS_MACHINE_SLOTS'] = '1'
        held = slots.take(True)
        out = {}
        env = slots.add_wait_tag(slots.add_wait_tag({}, 'job-a'), 'consume-b')
        worker = threading.Thread(target=lambda: out.update(held=slots.take(deadline=time.time() + 30)))
        try:
            with patch.dict(os.environ, env):
                worker.start()
                self._wait_for_tags({'job-a', 'consume-b'})
        finally:
            slots.release_all(held)
            worker.join(30)
            slots.release_all(out.get('held') or [])

    def test_a_queued_take_lists_its_wait_tag_until_it_is_served_and_an_untagged_one_lists_none(self):
        os.environ['HARNESS_MACHINE_SLOTS'] = '1'
        held = slots.take(True)
        out = {}
        worker = None

        def queued():
            out['held'] = slots.take(deadline=time.time() + 30)
        try:
            with patch.dict(os.environ, {slots.WAIT_TAG_ENV: 'tag-a'}):
                worker = threading.Thread(target=queued)
                worker.start()
                self._wait_for_tags({'tag-a'})
            slots.release_all(held)
            worker.join(30)
            self.assertIsNotNone(out.get('held'), 'the queued take was served')
            self.assertEqual(slots.waiting_tags(), set(), 'a served take no longer waits')
            slots.release_all(out['held'])
            out.clear()
            held = slots.take(True)
            worker = threading.Thread(target=queued)
            worker.start()
            self._wait_for_tickets(1)
            self.assertEqual(slots.waiting_tags(), set(), 'a ticket with no tag names nobody')
        finally:
            slots.release_all(held)
            if worker:
                worker.join(30)
            slots.release_all(out.get('held') or [])

    def test_a_queue_ticket_is_live_only_while_its_owner_holds_it(self):
        """The queue's one liveness fact: a ticket whose owner left is reclaimed by the probe, so a probe that cannot
        take the ticket is the only evidence its owner is still waiting."""
        queue = Path(self.folder) / 'queue'
        queue.mkdir(parents=True, exist_ok=True)
        with slots._TICKET_LOCK:
            name = slots._ticket_name(str(queue), False, pid=1)
        path = str(queue / name)
        live = slots._file_lock.acquire(path, 0)
        self.assertIsNotNone(live)
        try:
            self.assertTrue(slots._ticket_live(path), 'a ticket its owner holds is live')
        finally:
            slots.release(live)
        Path(path).write_text('stale', encoding='utf-8')
        self.assertFalse(slots._ticket_live(path), 'a ticket whose owner left is reclaimed by the probe')

    def test_a_dispatched_jobs_run_gives_up_its_place_in_a_full_pool_and_names_the_run_owed(self):
        os.environ['HARNESS_MACHINE_SLOTS'] = '1'
        held = slots.take(True)
        out = Path(self.tmp.name) / 'out.txt'
        argv = ['machine_slots.py', 'run', '--count', '2', '--', sys.executable, 'test_x.py']
        try:
            with patch.dict(os.environ, {'CLAUDE_CODE_SIDECAR': 'anthropic', 'CLAUDE_CODE_SIDECAR_KIND': 'author'}), \
                    patch.object(slots, 'JOB_WAIT_S', 0.3), patch.object(sys, 'argv', argv), \
                    open(out, 'w', encoding='utf-8') as fh, contextlib.redirect_stdout(fh), \
                    contextlib.redirect_stderr(fh):
                code = slots.main()
        finally:
            slots.release_all(held)
        text = out.read_text(encoding='utf-8')
        self.assertEqual(code, 2, 'the job waits one bounded call (JOB_WAIT_S), not for as long as the pool stays full')
        self.assertIn('test_x.py', text, 'the line names the run the job owes its dispatcher')

    def test_only_a_dispatched_non_gate_job_gets_the_bound(self):
        with patch.dict(os.environ, {'CLAUDE_CODE_SIDECAR': 'anthropic', 'CLAUDE_CODE_SIDECAR_KIND': 'author'}):
            self.assertIsNotNone(slots.job_deadline())
        with patch.dict(os.environ, {'CLAUDE_CODE_SIDECAR': 'anthropic', 'CLAUDE_CODE_SIDECAR_KIND': 'gate'}):
            self.assertIsNone(slots.job_deadline(), 'a gate job exists to run the wide run, queue included')
        with patch.dict(os.environ):
            os.environ.pop('CLAUDE_CODE_SIDECAR', None)
            os.environ.pop('CLAUDE_CODE_ENTRYPOINT', None)
            self.assertIsNone(slots.job_deadline(), 'the session itself is woken by its watcher and keeps its place')
            os.environ['CLAUDE_CODE_ENTRYPOINT'] = 'sdk-cli'
            self.assertIsNotNone(slots.job_deadline(), 'a claude -p child is a delegate whatever its sidecar marker')

    def _job(self, label, kind='author'):
        """The environment of a dispatched job named `label`; `_wait` bounds its one call to a fraction of a second."""
        env = {'CLAUDE_CODE_SIDECAR': 'anthropic', 'CLAUDE_CODE_SIDECAR_KIND': kind}
        if label:
            env['CLAUDE_CODE_SIDECAR_LABEL'] = label
        stack = contextlib.ExitStack()
        stack.enter_context(patch.dict(os.environ, env))
        stack.enter_context(patch.object(slots, 'JOB_WAIT_S', 0.3))
        if not label:
            os.environ.pop('CLAUDE_CODE_SIDECAR_LABEL', None)
            os.environ.pop('SC_LABEL', None)
        return stack

    def _ask(self):
        """The job's one bounded take, as `run` makes it."""
        return slots.take(notice=True, deadline=slots.job_deadline(), place=slots.job_label())

    def _job_that_missed_behind_a_head(self, label='job-a'):
        """One lane, held; an unbounded head queued; the job asks once and gives up behind it (its pid sorts before
        `later`'s, so the job came first). Then a waiter arrives that came after the job, the head is served and
        leaves, and the lane frees. Returns that later waiter's ticket."""
        os.environ['HARNESS_MACHINE_SLOTS'] = '1'
        holder = slots.take(True)
        head = self._plant(111)
        with self._job(label):
            self.assertIsNone(self._ask(), 'the job waits behind the head and owes its run')
        later = self._plant(999999999999)
        slots.release(head[1])
        slots.release_all(holder)
        return later

    def test_a_dispatched_jobs_retry_is_served_ahead_of_a_waiter_that_came_after_its_first_try(self):
        later = self._job_that_missed_behind_a_head()
        with self._job('job-a'):
            held = self._ask()
        self.assertIsNotNone(held, 'the retry queued behind a waiter that arrived after the job first asked')
        slots.release_all(held)
        self.assertEqual(slots._queued(str(Path(self.folder) / 'queue')), [later[0]], 'the later waiter keeps its ticket')

    def test_a_served_jobs_place_is_forgotten_so_its_next_run_queues_at_the_back(self):
        later = self._job_that_missed_behind_a_head()
        with self._job('job-a'):
            slots.release_all(self._ask())
        slots.release(later[1])
        queue = str(Path(self.folder) / 'queue')
        os.environ['HARNESS_MACHINE_SLOTS'] = '1'
        holder = slots.take(True)
        head = self._plant(111)
        newer = self._plant(999999999999)
        slots.release(head[1])
        slots.release_all(holder)
        with self._job('job-a'):
            self.assertIsNone(self._ask(), 'a served job asks again as a new arrival')
        self.assertEqual(slots._queued(queue), [newer[0]])

    def test_a_job_that_stays_away_past_the_kept_time_loses_its_place(self):
        later = self._job_that_missed_behind_a_head()
        with self._job('job-a'), patch.object(slots, 'PLACE_KEPT_S', -1):
            self.assertIsNone(self._ask(), 'a place kept past its time would hold the queue for a job that left')
        self.assertEqual(slots._queued(str(Path(self.folder) / 'queue')), [later[0]])

    def test_one_jobs_place_is_not_another_jobs(self):
        self._job_that_missed_behind_a_head('job-a')
        with self._job('job-b'):
            self.assertIsNone(self._ask(), 'a job that never asked has no place to keep')

    def test_a_dispatched_job_without_a_label_keeps_no_place(self):
        self._job_that_missed_behind_a_head('')
        with self._job(''):
            self.assertIsNone(self._ask())

    def test_a_gate_jobs_unbounded_take_records_no_place(self):
        os.environ['HARNESS_MACHINE_SLOTS'] = '1'
        holder = slots.take(True)
        try:
            with self._job('job-g', kind='gate'):
                self.assertIsNone(slots.take(False, deadline=time.time() + .2))
        finally:
            slots.release_all(holder)
        self.assertFalse((Path(self.folder) / 'places.json').exists())

    def test_run_keeps_the_jobs_place_across_retries_the_way_take_does(self):
        later = self._job_that_missed_behind_a_head()
        argv = ['machine_slots.py', 'run', '--count', '2', '--', sys.executable, '-c', 'pass']
        with self._job('job-a'), patch.object(sys, 'argv', argv):
            self.assertEqual(slots.main(), 0, 'the retried run waited behind a waiter that came after its first try')
        self.assertEqual(slots._queued(str(Path(self.folder) / 'queue')), [later[0]])

    def _whole_run(self, label, *argv, pid=None):
        """The job `label` asks once through `run` with `argv`: 0 when it was served, 2 when its bounded call missed.
        `pid` is the job's own session process (`CLAUDE_PID`)."""
        argv = ['machine_slots.py', 'run', *argv, '--', sys.executable, '-c', 'pass']
        with self._job(label), patch.dict(os.environ, {'CLAUDE_PID': str(pid)} if pid else {}), \
                patch.object(sys, 'argv', argv), contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            return slots.main()

    def _arrives(self, count=1, exclusive=False):
        """A take by a caller that is no job, waiting briefly: the slot names it got, or None."""
        held = slots.take(exclusive, count, deadline=time.time() + .3)
        if held is None:
            return None
        names = sorted(Path(handle.path).name for handle in held)
        slots.release_all(held)
        return names

    def _missed_whole(self, *argv, pid=None):
        """A four-lane pool with one general lane held, where the job `job-a` asked for the machine and missed.
        Returns the holder's lanes."""
        os.environ['HARNESS_MACHINE_SLOTS'] = '4'
        holder = slots.take()
        self.addCleanup(slots.release_all, holder)
        self.assertEqual(self._whole_run('job-a', *argv, pid=pid), 2)
        return holder

    def test_a_missed_every_lane_place_admits_nothing_before_the_jobs_retry(self):
        holder = self._missed_whole('--count', 'every')
        self.assertIsNone(self._arrives(count=2), 'a wide take that got in between two calls outlasts the retry')
        self.assertIsNone(self._arrives(), 'a one-lane take can hold for longer than a bounded call')
        slots.release_all(holder)
        self.assertEqual(self._whole_run('job-a', '--count', 'every'), 0)
        self.assertIsNotNone(self._arrives(), 'a served job keeps nobody out')

    def test_a_missed_exclusive_place_admits_nothing_either(self):
        self._missed_whole('--exclusive')
        self.assertIsNone(self._arrives(count=2))
        self.assertIsNone(self._arrives())

    def test_a_take_already_queued_is_not_admitted_when_the_every_lane_call_misses(self):
        os.environ['HARNESS_MACHINE_SLOTS'] = '4'
        holder = slots.take()
        self.addCleanup(slots.release_all, holder)
        got = {}
        def queued():
            self._wait_for_tickets(1)
            # Named, because this thread shares the job's environment and would read as the job itself.
            got['lanes'] = slots.take(False, 2, deadline=time.time() + 2, place='other')
            got['admitted'] = got['lanes'] is not None
        thread = threading.Thread(target=queued)
        thread.start()
        code = self._whole_run('job-a', '--count', 'every')
        thread.join(30)
        slots.release_all(got.get('lanes'))
        self.assertEqual(code, 2)
        self.assertFalse(got['admitted'], 'the lanes the missed call let go went to the take queued behind it')

    def test_two_kept_whole_machine_places_are_served_in_the_order_they_first_asked(self):
        holder = self._missed_whole('--count', 'every')
        self.assertEqual(self._whole_run('job-b', '--count', 'every'), 2)
        slots.release_all(holder)
        self.assertEqual(self._whole_run('job-b', '--count', 'every'), 2, 'job-a asked first')
        self.assertEqual(self._whole_run('job-a', '--count', 'every'), 0)
        self.assertEqual(self._whole_run('job-b', '--count', 'every'), 0)

    def test_the_jobs_own_narrower_run_passes_its_place_and_keeps_it(self):
        self._missed_whole('--count', 'every')
        self.assertEqual(self._whole_run('job-a', '--count', '2'), 0, 'a job is never held behind its own place')
        self.assertIsNone(self._arrives(), 'the run it got between retries dropped its whole-machine place')

    def test_a_place_past_the_kept_time_keeps_nobody_out(self):
        self._missed_whole('--count', 'every')
        with patch.object(slots, 'PLACE_KEPT_S', -1):
            self.assertIsNotNone(self._arrives(count=2))

    def test_a_place_stands_only_while_the_jobs_process_does(self):
        self._missed_whole('--count', 'every', pid=os.getpid())
        self.assertIsNone(self._arrives())
        if os.name != 'nt':
            return  # off Windows the kept time alone ends a place
        gone = subprocess.Popen([sys.executable, '-c', 'pass'])
        gone.wait()
        self.assertEqual(self._whole_run('job-a', '--count', 'every', pid=gone.pid), 2)
        self.assertIsNotNone(self._arrives(), 'a job that returned never retries, so its place holds the pool for nothing')

    def test_windows_root_ignores_proof_home(self):
        with patch.object(slots.os, 'name', 'nt'), patch.dict(os.environ, {'USERPROFILE': 'C:/Users/worker', 'HOME': 'X:/fixture'}):
            os.environ.pop('HARNESS_SLOT_DIR')
            self.assertEqual(slots.slot_dir().replace('\\', '/'), 'C:/Users/worker/.claude/.harness_slots')

    def test_a_count_take_that_misses_its_deadline_returns_its_partial_hold(self):
        first = slots.take(False)
        try:
            self.assertIsNone(slots.take(False, 2, deadline=time.time()))
            second = slots.take(False, deadline=time.time())
            self.assertIsNotNone(second, 'failed two-slot admission must return its partial hold')
            slots.release_all(second)
        finally:
            slots.release_all(first)

    def test_a_lane_lease_leaves_a_take_and_an_end_row_and_a_missed_deadline_one_end_row(self):
        held = slots.take(holder=json.dumps({'pid': 7, 'label': 'job-x', 'command': 'c', 'checkout': 'C:/w'}))
        try:
            self.assertIsNone(slots.take(True, deadline=time.time() + 0.3))
        finally:
            slots.release_all(held)
        slots.release_all(held)
        rows = [json.loads(line) for line in Path(self.folder, 'leases.jsonl').read_text(encoding='utf-8').splitlines()]
        self.assertEqual([(r['event'], r.get('ended')) for r in rows], [('take', None), ('end', 'deadline'), ('end', 'released')],
                         'a second release of the same lease writes nothing')
        take, missed, end = rows
        self.assertEqual(take['id'], end['id'])
        self.assertNotEqual(take['id'], missed['id'])
        self.assertEqual((take['pool'], take['pid'], take['label'], take['ask']['lanes'], take['got']['lanes']),
                         ('lane', 7, 'job-x', 1, [0]))
        self.assertEqual(missed['ask']['lanes'], 'every')
        self.assertGreaterEqual(missed['wait']['lane'], 0.25)

    def test_a_case_pool_in_a_full_pool_runs_one_at_a_time_at_once_and_holds_nothing(self):
        held = slots.take(True)
        try:
            with patch.dict(os.environ, {'HARNESS_MACHINE_ROOT': self.folder}), slots.parallel_budget(4) as width:
                self.assertEqual(width, 1)
                self.assertNotIn('HARNESS_SLOT_BUDGET', os.environ, 'it holds no slot, so it loans none')
        finally:
            slots.release_all(held)

    def test_a_case_pool_that_finds_one_free_slot_runs_one_at_a_time_and_leaves_it(self):
        os.environ['HARNESS_MACHINE_SLOTS'] = '3'
        held = slots.take(False, 2)
        try:
            with patch.dict(os.environ, {'HARNESS_MACHINE_ROOT': self.folder}), slots.parallel_budget(4) as width:
                self.assertEqual(width, 1)
                free = slots.take(False, deadline=time.time(), inherit=False)
                self.assertIsNotNone(free, 'one process takes no slot, so the free one stays free')
                slots.release_all(free)
        finally:
            slots.release_all(held)

    def test_a_lone_proof_takes_no_slot_and_a_sharded_one_takes_what_it_runs(self):
        import harness_tests
        attempt = harness_tests._attempt
        asked = []

        def take(exclusive, count=1, split=None):
            asked.append((exclusive, count))
            return []
        ctx = attempt.RunContext(root=self.tmp.name, take=take, release=lambda held: None,
                                 launch=lambda job: ('pass', 0.0, ''))
        for shards in (1, 3):
            done = attempt.run(ctx, attempt.AttemptJob(proof='test_x.py', shards=shards))
            self.assertEqual(done.status, 'pass')
        self.assertEqual(asked, [(False, 3)])

    def test_nested_budget_can_borrow_free_cases(self):
        os.environ['HARNESS_MACHINE_SLOTS'] = '3'
        held = slots.take(False)
        try:
            with patch.dict(os.environ, {'HARNESS_SLOT_BUDGET': '1', 'HARNESS_MACHINE_ROOT': self.folder, 'HARNESS_TEST_JOBS': '8', 'HARNESS_DEADLINE': str(time.time() - 1)}):
                with slots.parallel_budget(4) as width:
                    self.assertEqual(width, 3, 'the parent lane and the two free ones')
                    self.assertIsNone(slots.take(False, deadline=time.time(), inherit=False))
            available = slots.take(False, deadline=time.time())
            self.assertIsNotNone(available)
            slots.release_all(available)
        finally:
            slots.release_all(held)

    def test_a_borrowed_extra_lane_leaves_an_end_row_when_the_budget_closes(self):
        os.environ['HARNESS_MACHINE_SLOTS'] = '4'
        with patch.dict(os.environ, {'HARNESS_MACHINE_ROOT': self.folder}):
            os.environ.pop('HARNESS_SLOT_BUDGET', None)
            with slots.parallel_budget(3) as width:
                self.assertEqual(width, 3)
        rows = [json.loads(line) for line in Path(self.folder, 'leases.jsonl').read_text(encoding='utf-8').splitlines()]
        takes = {r['id'] for r in rows if r['event'] == 'take'}
        ends = {r['id'] for r in rows if r['event'] == 'end'}
        self.assertEqual(len(takes), 3, 'one slot per worker')
        self.assertEqual(takes, ends, 'every lane a budget took ends with a row, borrowed extras included')

    def test_exclusive_waiter_drains_without_new_work_entering(self):
        first = slots.take(False)
        acquired, release = threading.Event(), threading.Event()
        def waiter():
            held = slots.take(True, deadline=time.time() + 10)
            if held is not None:
                acquired.set()
                release.wait(10)
                slots.release_all(held)
        worker = threading.Thread(target=waiter)
        worker.start()
        try:
            self._wait_for_tickets(1)
            self.assertIsNone(slots.take(False, 2, deadline=time.time()), 'no wide work enters during the drain')
            self.assertIsNone(slots.take(False, deadline=time.time()), 'the free lane belongs to the drain')
            slots.release_all(first)
            first = []
            self.assertTrue(acquired.wait(10))
        finally:
            slots.release_all(first)
            release.set()
            worker.join(10)
        self.assertFalse(worker.is_alive())

    def test_a_one_lane_take_behind_a_waiting_whole_machine_take_waits(self):
        # A stream of one-lane takes would otherwise win each freed lane from the waiting head.
        _name, head = self._plant(111, exclusive='every')
        self.assertIsNone(slots.take(False, deadline=time.time()))
        slots.release(head)
        small = slots.take(False, deadline=time.time())
        self.assertIsNotNone(small)
        slots.release_all(small)

    def test_a_whole_machine_take_drains_the_pool(self):
        first, second = slots.take(False), slots.take(False)
        acquired, release, got = threading.Event(), threading.Event(), []
        def waiter():
            held = slots.take(count='every', deadline=time.time() + 10)
            if held is not None:
                got.append(len(held))
                acquired.set()
                release.wait(10)
                slots.release_all(held)
        worker = threading.Thread(target=waiter)
        worker.start()
        try:
            self._wait_for_tickets(1)
            slots.release_all(second)
            second = []
            self.assertIsNone(slots.take(False, deadline=time.time()), 'the freed lane belongs to the drain')
            slots.release_all(first)
            first = []
            self.assertTrue(acquired.wait(10))
            self.assertEqual(got, [2])
        finally:
            slots.release_all(first)
            slots.release_all(second)
            release.set()
            worker.join(10)

    def test_run_holds_every_lane_whatever_its_command_is_charged(self):
        # A pytest command is charged its workers; that charge must not replace an every-lane ask.
        proof = Path(self.tmp.name) / 'test_load.py'
        proof.write_text('def test_runs():\n    pass\n', encoding='utf-8')
        held = slots.take(False)
        try:
            out = subprocess.run([sys.executable, str(TOOLS / 'machine_slots.py'), 'run', '--count', 'every',
                                  '--deadline', str(time.time() + 1), '--', sys.executable, '-m', 'pytest', '-q',
                                  '-p', 'no:cacheprovider', '--rootdir', self.tmp.name, str(proof)],
                                 capture_output=True, text=True, cwd=self.tmp.name)
        finally:
            slots.release_all(held)
        self.assertEqual(out.returncode, 2, out.stdout + out.stderr)
        rows = [json.loads(line) for line in Path(self.folder, 'leases.jsonl').read_text(encoding='utf-8').splitlines()]
        self.assertEqual([r['ask']['lanes'] for r in rows if r.get('ended') == 'deadline'], ['every'])

    def test_the_cli_every_lane_run_shows_on_every_lane_and_the_broker_takes_it(self):
        tool = str(TOOLS / 'machine_slots.py')
        proc = subprocess.Popen([sys.executable, tool, 'run', '--count', 'every', '--', sys.executable, '-c',
                                 'import time; time.sleep(20)'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            until = time.time() + 30
            while len(slots.lane_holders()) < 2 and time.time() < until and proc.poll() is None:
                time.sleep(.05)
            rows = slots.lane_holders()
            self.assertEqual([r['pid'] for r in rows], [proc.pid, proc.pid])
            self.assertIn('--count every', rows[0]['command'])
        finally:
            proc.kill()
            proc.wait()
        broker = subprocess.run([sys.executable, tool, 'broker', '--count', 'every', '--deadline', str(time.time() + 10)],
                                input='', capture_output=True, text=True)
        self.assertEqual(json.loads(broker.stdout.splitlines()[0]), {'held': 2, 'cores': os.cpu_count()}, broker.stderr)

    def test_an_older_harness_taker_cannot_starve_an_exclusive_head(self):
        """A harness from before the queue (another project's, an old worktree's) shares this pool. Each of its
        workers claims any free slot once drain.lock is free and holds it for a whole proof; its workers overlap,
        so some slot is nearly always held. The exclusive head must still get the machine."""
        folder, stop = Path(self.folder), threading.Event()
        folder.mkdir(parents=True, exist_ok=True)

        def older_worker(offset):
            time.sleep(offset)
            while not stop.is_set():
                probe = slots._file_lock.acquire(str(folder / 'drain.lock'), 0)
                if not probe:
                    time.sleep(.005)
                    continue
                slots._file_lock.release(probe)
                taken = None
                for index in range(2):
                    taken = slots._file_lock.acquire(str(folder / ('slot-%d.lock' % index)), 0)
                    if taken:
                        break
                if taken:
                    time.sleep(.04)
                    slots._file_lock.release(taken)

        workers = [threading.Thread(target=older_worker, args=(offset,)) for offset in (0, .02)]
        for worker in workers:
            worker.start()
        try:
            time.sleep(.1)
            got = slots.take(True, deadline=time.time() + 5)
            self.assertIsNotNone(got, 'the exclusive head never got the machine while an older taker ran')
            self.assertEqual(len(got), 2)
            slots.release_all(got)
        finally:
            stop.set()
            for worker in workers:
                worker.join(10)

    def _ordered_takers(self, kinds):
        """One taker per kind ('x' exclusive, 's' shared), queued in that order behind a held lane; returns the
        order they were served in and each taker's `split`."""
        os.environ['HARNESS_MACHINE_SLOTS'] = '1'
        holder = slots.take(False)
        served, splits, threads = [], {}, []
        for index, kind in enumerate(kinds):
            splits[index] = {}
            def taker(index=index, kind=kind):
                held = slots.take(kind == 'x', deadline=time.time() + 20, split=splits[index])
                served.append(index)
                time.sleep(.05)
                slots.release_all(held)
            thread = threading.Thread(target=taker)
            thread.start()
            threads.append(thread)
            self._wait_for_tickets(index + 1)
        # The head reports a collect phase once it has held drain.lock across a scan the held lane failed.
        until = time.monotonic() + 10
        while not splits[0].get('collect') and time.monotonic() < until:
            time.sleep(.01)
        slots.release_all(holder)
        for thread in threads:
            thread.join(20)
        return served, splits

    def test_exclusive_takers_queued_together_share_one_drain(self):
        """Measured 2026-11-19: runs each took the whole machine for proofs that ran alone, interleaved with shared
        work, and every exclusive take after shared work waited out the longest running lane again; a shared run
        waited 2441 s for about 340 s of proofs. Exclusive tickets are served together, ahead of shared ones."""
        served, _ = self._ordered_takers('xsx')
        self.assertEqual(served, [0, 2, 1])

    def test_shared_tickets_still_go_in_arrival_order_behind_an_exclusive_head(self):
        served, _ = self._ordered_takers('xss')
        self.assertEqual(served, [0, 1, 2])

    def _head_overtaken_by_exclusive(self, width, shared_count):
        """A shared head holds drain.lock behind a full pool, an exclusive ticket then queues ahead of it, and the
        holder releases. Returns the order the two were served in."""
        os.environ['HARNESS_MACHINE_SLOTS'] = str(width)
        holder = slots.take(False)
        served, threads, events = [], [], {}
        def taker(name, exclusive, count):
            events[name] = threading.Event()
            held = slots.take(exclusive, count, deadline=time.time() + 8)
            if held is not None:
                served.append(name)
                events[name].set()
                time.sleep(.1)
                slots.release_all(held)
        try:
            threads.append(threading.Thread(target=taker, args=('shared', False, shared_count)))
            threads[-1].start()
            self._wait_for_tickets(1)
            drain = Path(self.folder) / 'drain.lock'
            until = time.monotonic() + 5
            while not drain.exists() and time.monotonic() < until:
                time.sleep(.01)
            self.assertTrue(drain.exists(), 'the shared head never took drain.lock')
            threads.append(threading.Thread(target=taker, args=('exclusive', True, 1)))
            threads[-1].start()
            self._wait_for_tickets(2)
            time.sleep(.2)
        finally:
            slots.release_all(holder)
        for thread in threads:
            thread.join(20)
        return served, events

    def test_a_head_overtaken_by_an_exclusive_ticket_lets_it_have_the_machine(self):
        """Observed 2026-11-21: a shared broker held drain.lock with no slot held and the whole pool free for 47
        minutes, and 61 tickets queued behind it. It had taken drain.lock as head; an exclusive ticket then went
        ahead of it, so it stopped collecting but kept drain.lock, which the exclusive head needs."""
        served, _ = self._head_overtaken_by_exclusive(1, 1)
        self.assertEqual(served, ['exclusive', 'shared'], 'the exclusive head waited for the shared head to give up')

    def test_an_overtaken_head_returns_the_slots_it_had_collected(self):
        served, _ = self._head_overtaken_by_exclusive(2, 2)
        self.assertEqual(served, ['exclusive', 'shared'], 'the exclusive head waited for a slot the shared head kept')

    def test_a_take_reports_where_its_wait_went(self):
        _, splits = self._ordered_takers('xs')
        self.assertGreater(splits[0].get('collect', 0), 0, 'the exclusive head collected while a lane ran')
        self.assertGreater(splits[1].get('behind', 0), 0, 'the shared taker waited behind the exclusive head')

    def _queued(self, deadline=10):
        """A taker that waits in its own thread; returns (thread, result dict)."""
        result = {}
        def wait():
            held = slots.take(False, deadline=time.time() + deadline)
            result['at'] = time.monotonic()
            result['held'] = held
        thread = threading.Thread(target=wait)
        thread.start()
        return thread, result

    def _wait_for_tickets(self, count):
        queue = Path(self.folder) / 'queue'
        while not queue.is_dir() or len(slots._queued(str(queue))) < count:
            time.sleep(.01)

    def _wait_for_tags(self, tags):
        """On Windows a ticket is visible in the queue before its note is written, so a count of tickets does not show the tags."""
        while slots.waiting_tags() != tags:
            time.sleep(.01)

    def test_waiters_are_served_in_arrival_order_and_a_releaser_cannot_jump_them(self):
        os.environ['HARNESS_MACHINE_SLOTS'] = '1'
        holder = slots.take(False)
        first, a = self._queued()
        self._wait_for_tickets(1)
        second, b = self._queued()
        self._wait_for_tickets(2)
        slots.release_all(holder)
        # A holder that re-takes at once, and a borrower that never waits, both queue behind the waiters.
        self.assertIsNone(slots.take(False, deadline=time.time(), inherit=False))
        first.join(10)
        self.assertIsNotNone(a.get('held'))
        self.assertNotIn('held', b, 'the second waiter was served before the first released')
        slots.release_all(a['held'])
        second.join(10)
        self.assertIsNotNone(b.get('held'))
        self.assertLess(a['at'], b['at'])
        slots.release_all(b['held'])

    def test_a_queued_taker_says_so_on_stderr_only_when_asked(self):
        import io
        os.environ['HARNESS_MACHINE_SLOTS'] = '1'
        holder = slots.take(False)
        try:
            with patch.object(slots, 'NOTICE_AFTER', 0), patch.object(sys, 'stderr', io.StringIO()) as err:
                self.assertIsNone(slots.take(False, deadline=time.time() + .3, notice=True))
                self.assertIn('queued', err.getvalue())
                self.assertIn(str(os.getpid()), err.getvalue(), 'the queued line names the pid holding the pool')
                err.truncate(0)
                self.assertIsNone(slots.take(False, deadline=time.time() + .3))
                self.assertEqual(err.getvalue(), '')
        finally:
            slots.release_all(holder)

    def test_a_guard_says_it_queued_only_when_asked(self):
        import io
        os.environ['HARNESS_MACHINE_SLOTS'] = '1'
        os.environ['HARNESS_DEADLINE'] = str(time.time() + .3)
        self.addCleanup(os.environ.pop, 'HARNESS_DEADLINE', None)
        holder = slots.take(False)
        try:
            with patch.object(slots, 'NOTICE_AFTER', 0), patch.object(sys, 'stderr', io.StringIO()) as err:
                with self.assertRaises(slots.SlotStoreError), slots.guard(notice=True):
                    pass
                self.assertIn('queued', err.getvalue())
                err.truncate(0)
                with self.assertRaises(slots.SlotStoreError), slots.guard():
                    pass
                self.assertEqual(err.getvalue(), '')
        finally:
            slots.release_all(holder)

    def _plant(self, pid, exclusive=False):
        """A live ticket another process (named `pid`) holds in the queue, named by production's own rule."""
        queue = Path(self.folder) / 'queue'
        queue.mkdir(parents=True, exist_ok=True)
        with slots._TICKET_LOCK:
            name = slots._ticket_name(str(queue), exclusive, pid=pid)
            handle = slots._file_lock.acquire(str(queue / name), 0)
        self.assertIsNotNone(handle)
        self.addCleanup(slots.release, handle)
        return name, handle

    def _served_order(self, tickets):
        """Release the head ticket, over and over, as admission would; returns the names in that order."""
        queue, order = str(Path(self.folder) / 'queue'), []
        live = dict(tickets)
        while live:
            head = [name for name in live if not slots._live_ticket_before(queue, name)]
            self.assertEqual(len(head), 1, 'exactly one ticket is the head')
            order.append(head[0])
            slots.release(live.pop(head[0]))
        return order

    def test_a_callers_nth_ticket_waits_behind_every_other_callers_first_n_minus_one(self):
        """Shared tickets are first come first served per caller, round-robin across callers, so one caller's
        many tickets never queue a lone caller's single ticket behind all of them."""
        many = [self._plant(111) for _ in range(3)]
        lone = self._plant(222)
        other = self._plant(333)
        order = self._served_order(many + [lone, other])
        self.assertEqual(order[0], many[0][0])
        self.assertEqual(set(order[1:3]), {lone[0], other[0]}, 'each other caller\'s first ticket goes before the many-ticket caller\'s second')
        self.assertEqual(order[3:], [many[1][0], many[2][0]], 'a caller\'s tickets keep arrival order')

    def test_a_caller_that_arrives_late_joins_the_current_round_not_the_end(self):
        many = [self._plant(111) for _ in range(4)]
        time.sleep(.2)
        lone = self._plant(222)
        order = self._served_order(many + [lone])
        self.assertEqual(order.index(lone[0]), 1)

    def test_a_releaser_that_takes_again_queues_behind_the_waiting_callers_next_ticket(self):
        waiting = [self._plant(111) for _ in range(3)]
        churner = self._plant(222)
        slots.release(churner[1])
        again = self._plant(222)
        order = self._served_order(waiting + [again])
        self.assertEqual(order[:2], [waiting[0][0], again[0]])
        self.assertEqual(order[2:], [waiting[1][0], waiting[2][0]])

    def test_a_ticket_from_a_checkout_without_rounds_is_never_served_after_a_newer_one(self):
        """The pool is shared by checkouts at different harness versions; an old one orders by arrival only."""
        queue = Path(self.folder) / 'queue'
        queue.mkdir(parents=True)
        old = ['%020d-%d-%d.lock' % (time.time_ns() + i, 999, i) for i in range(3)]
        handles = [(name, slots._file_lock.acquire(str(queue / name), 0)) for name in old]
        fresh = [self._plant(111), self._plant(222)]
        order = self._served_order(handles + fresh)
        self.assertEqual(order[:3], old)

    def test_a_process_queuing_many_tickets_at_once_spaces_them_by_round(self):
        os.environ['HARNESS_MACHINE_SLOTS'] = '1'
        holder = slots.take(False)
        threads = [threading.Thread(target=lambda: slots.release_all(slots.take(False, deadline=time.time() + 8))) for _ in range(6)]
        for thread in threads:
            thread.start()
        self._wait_for_tickets(6)
        keys = sorted(int(name.split('-')[0]) for name in slots._queued(str(Path(self.folder) / 'queue')))
        self.assertEqual(len(set(k // slots._ROUND_NS for k in keys)), 6, 'tickets queued together shared a round')
        slots.release_all(holder)
        for thread in threads:
            thread.join(10)

    def test_a_ticket_being_created_is_not_a_ticket(self):
        """On POSIX a lock is created as `<name>.<hex>.new` and hard-linked to its name, so the queue briefly holds
        both. Ticket order and every count of the queue read only finished `.lock` names."""
        queue = Path(self.folder) / 'queue'
        queue.mkdir(parents=True, exist_ok=True)
        (queue / ('%020d-424242-1-qx.lock.0011223344556677.new' % 5)).write_bytes(b'')
        name = slots._ticket_name(str(queue), False)
        self.assertGreater(int(name.split('-')[0]), 10 ** 9, 'a staged twin set the shared key floor')
        self.assertEqual(slots._queued(str(queue)), [])

    def test_a_lone_caller_is_admitted_before_a_many_ticket_callers_second(self):
        os.environ['HARNESS_MACHINE_SLOTS'] = '1'
        first = self._plant(111)
        self._plant(111)
        self._plant(111)
        thread, lone = self._queued()
        self._wait_for_tickets(4)
        time.sleep(.3)
        self.assertNotIn('held', lone, 'the head ticket is served first')
        slots.release(first[1])
        thread.join(10)
        self.assertIsNotNone(lone.get('held'), 'the lone ticket waited behind the second and third older tickets')
        slots.release_all(lone['held'])

    def test_an_exclusive_ticket_still_goes_ahead_of_every_shared_round(self):
        shared = [self._plant(111) for _ in range(2)]
        exclusive = self._plant(222, exclusive=True)
        later = self._plant(333, exclusive=True)
        order = self._served_order(shared + [exclusive, later])
        self.assertEqual(order, [exclusive[0], later[0], shared[0][0], shared[1][0]])

    def test_a_dead_waiters_ticket_does_not_block_the_line(self):
        os.environ['HARNESS_MACHINE_SLOTS'] = '1'
        crash = subprocess.run([sys.executable, '-c',
            "import sys,os,time;sys.path.insert(0,sys.argv[1]);import machine_slots as s;"
            "h=s.take(False);import threading;threading.Thread(target=lambda:s.take(False,deadline=time.time()+30),daemon=True).start();"
            "time.sleep(1);os._exit(0)", str(TOOLS)], env=dict(os.environ))
        self.assertEqual(crash.returncode, 0)
        held = slots.take(False, deadline=time.time() + 10)
        self.assertIsNotNone(held, 'a crashed waiter left a ticket that still blocks admission')
        slots.release_all(held)

    def test_dead_broker_releases_and_two_processes_share_the_cap(self):
        env = dict(os.environ, HARNESS_MACHINE_SLOTS='1')
        cmd = [sys.executable, str(TOOLS / 'machine_slots.py'), 'broker', '--count', '1']
        first = subprocess.Popen(cmd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.assertEqual(json.loads(first.stdout.readline())['held'], 1)
        second = subprocess.Popen(cmd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        line = []
        ready = threading.Event()
        thread = threading.Thread(target=lambda: (line.append(second.stdout.readline()), ready.set()))
        thread.start()
        try:
            self.assertFalse(ready.wait(.15), 'second process must queue behind the held slot')
            first.stdin.close()
            self.assertEqual(first.wait(), 0)
            self.assertTrue(ready.wait(10))
            self.assertEqual(json.loads(line[0])['held'], 1)
        finally:
            for child in (first, second):
                if not child.stdin.closed:
                    child.stdin.close()
                child.wait()
                child.stdout.close()
            thread.join(10)
        # Abrupt interpreter exit leaves a stale filename, not a live lease.
        crash = subprocess.run([sys.executable, '-c',
            "import sys,os;sys.path.insert(0,sys.argv[1]);import machine_slots as s;s.take(False);os._exit(0)", str(TOOLS)], env=env)
        self.assertEqual(crash.returncode, 0)
        held = slots.take(True, deadline=time.time() + 5)
        self.assertIsNotNone(held)
        slots.release_all(held)

    def test_wsl_hands_a_windows_pool_path_to_the_broker_unchanged(self):
        # wslpath -w mangles a path that is already Windows-style (drops its separators).
        with patch.object(slots, '_wsl_path', side_effect=AssertionError('wslpath must not touch a Windows path')):
            self.assertEqual(slots._windows_folder(r'C:\pool\slots'), r'C:\pool\slots')
        with patch.object(slots, '_wsl_path', return_value=r'C:\mapped') as mapped:
            self.assertEqual(slots._windows_folder('/mnt/c/pool'), r'C:\mapped')
            mapped.assert_called_once_with('/mnt/c/pool', '-w')

    def test_wsl_uses_windows_broker_or_fails_closed(self):
        with patch.object(slots, 'is_wsl', return_value=True), patch.object(slots, '_windows_bridge', side_effect=slots.SlotStoreError('no bridge')):
            os.environ.pop('HARNESS_SLOT_DIR')
            with self.assertRaisesRegex(slots.SlotStoreError, 'no bridge'):
                slots.take(False)

    def test_wsl_broker_receives_the_callers_holder_as_one_argument(self):
        folder = r'C:\pool\slots'
        bridge = ['windows-python', 'machine_slots.py']
        with patch.object(slots, 'is_wsl', return_value=True), \
                patch.object(slots, '_windows_bridge', return_value=bridge), \
                patch.object(slots.subprocess, 'Popen') as popen, \
                patch.dict(os.environ, {'CLAUDE_CODE_SIDECAR_LABEL': 'caller with spaces'}):
            proc = popen.return_value
            proc.stdin.closed = False
            proc.stdout.readline.return_value = '{"held": 1}\n'
            held = slots.take(folder=folder, width=1)
        try:
            argv = popen.call_args.args[0]
            self.assertEqual(argv[:-2], bridge + ['broker', '--folder', folder, '--width', '1', '--count', '1'])
            self.assertEqual(argv[-2], '--holder')
            note = json.loads(argv[-1])
            self.assertEqual(note['pid'], os.getpid())
            self.assertEqual(note['label'], 'caller with spaces')
        finally:
            slots.release_all(held)
        proc.stdin.close.assert_called_once()

    def test_busy_count_takes_a_broker_held_lane_that_has_no_path(self):
        # A WSL caller holds its lane through the Windows broker: the handle is a _Proxy with no slot path.
        folder = tempfile.mkdtemp(prefix='busy_lanes_')
        proxy = slots._Proxy(None)
        with patch.object(slots._file_lock, 'acquire', side_effect=lambda path, *_a: 'probe'), \
                patch.object(slots._file_lock, 'release'):
            self.assertEqual(slots.busy_lanes(folder, 3, [proxy]), 1)
        with patch.object(slots._file_lock, 'acquire',
                          side_effect=lambda path, *_a: None if path.endswith('slot-0.lock') else 'probe'), \
                patch.object(slots._file_lock, 'release'):
            self.assertEqual(slots.busy_lanes(folder, 3, [proxy]), 1, 'the probe of its own slot is not a second lane')

    def test_case_pool_uses_one_lane_when_pool_full(self):
        sys.path.insert(0, str(ROOT / '.claude/tests'))
        import _case_pool
        held = slots.take(True)
        try:
            with patch.dict(os.environ, {'HARNESS_SLOT_BUDGET': '1', 'HARNESS_MACHINE_ROOT': self.folder}):
                with _case_pool._budget(4) as width:
                    self.assertEqual(width, 1)
                self.assertEqual(_case_pool._jobs(8), 8, 'requested case width stays an input, not the admitted width')
        finally:
            slots.release_all(held)

    def test_manual_case_pool_callers_hold_a_budget(self):
        # A proof that sizes its own ThreadPoolExecutor from _case_pool's width must hold the budget for it.
        for path in sorted((ROOT / '.claude/tests').glob('test_*.py')):
            text = path.read_text(encoding='utf-8')
            if path.name != Path(__file__).name and '_case_jobs(' in text and 'ThreadPoolExecutor(' in text:
                with self.subTest(path=path.name):
                    self.assertTrue('with _case_budget(' in text, path.name + ': a requested width is not admission')

    def _lane_holder(self):
        """A real lane holder in another process (`machine_slots.py run`), on the planted pool."""
        proc = subprocess.Popen([sys.executable, str(TOOLS / 'machine_slots.py'), 'broker', '--count', '1'],
                                stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        def stop():
            if proc.poll() is None:
                proc.kill()
            proc.wait()
            proc.stdin.close()
        self.addCleanup(stop)
        deadline = time.time() + 60
        while time.time() < deadline:
            rows = slots.lane_holders()
            if rows:
                return proc, rows
            if proc.poll() is not None:
                self.fail('the planted lane holder exited with %r' % (proc.returncode,))
            time.sleep(.05)
        self.fail('the planted lane holder took no lane')

    def test_lane_holders_names_a_live_holder_from_the_note_it_wrote(self):
        proc, rows = self._lane_holder()
        self.assertEqual([r['pid'] for r in rows], [proc.pid], 'the note names the holder process, and only it')
        self.assertIn('machine_slots.py', rows[0]['command'])
        self.assertTrue(rows[0]['checkout'], 'the note carries the checkout the holder runs in')
        self.assertGreaterEqual(rows[0]['heldSeconds'], 0)
        self.assertRegex(rows[0]['since'], r'^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$')
        self.assertNotIn(os.getpid(), [r['pid'] for r in rows], 'this process is never its own holder')

    def test_a_handoff_between_the_note_snapshot_and_the_probe_never_names_the_old_holder(self):
        """The note read and the busy probe are two observations of one lock file. A holder can release and the
        next acquire between them; the row must bind to the holder the probe saw busy, or be omitted, never to the
        previous holder's note."""
        proc, _ = self._lane_holder()
        path = str(next(Path(self.folder).glob('slot-*.lock')))
        stale = json.dumps({'pid': 424242, 'label': 'gone', 'command': 'old holder', 'checkout': '/old'})
        with patch.object(slots, '_lane_rows', return_value=[(path, stale, time.time() - 30)]):
            named = slots.lane_holders()
        self.assertNotIn(424242, [r['pid'] for r in named],
                         'the note from before the handoff is attributed to the holder now busy')
        self.assertEqual([r['pid'] for r in named], [proc.pid],
                         'the row names the holder the busy probe observed')

    def test_lane_holders_skips_a_note_whose_holder_died(self):
        proc, _ = self._lane_holder()
        notes = list(Path(self.folder).glob('slot-*.lock'))
        self.assertTrue(notes, 'the holder left its note on the slot it took')
        proc.kill()
        proc.wait()
        deadline = time.time() + 60
        while time.time() < deadline and slots.lane_holders():
            time.sleep(.05)
        self.assertEqual(slots.lane_holders(), [], "a crashed holder's note names no holder")
        self.assertFalse(notes[0].exists(), "the probe reclaims the crashed holder's note")

    def test_the_cli_prints_holders_as_json_and_as_a_line(self):
        proc, _ = self._lane_holder()
        out = subprocess.run([sys.executable, str(TOOLS / 'machine_slots.py'), 'holders', '--json', '--folder', self.folder],
                             capture_output=True, text=True)
        self.assertEqual(out.returncode, 0, out.stderr)
        rows = json.loads(out.stdout)
        self.assertEqual([r['pid'] for r in rows], [proc.pid])
        human = subprocess.run([sys.executable, str(TOOLS / 'machine_slots.py'), 'holders', '--folder', self.folder],
                               capture_output=True, text=True)
        self.assertEqual(human.returncode, 0, human.stderr)
        self.assertIn('pid=%d ' % proc.pid, human.stdout)

if __name__ == '__main__':
    unittest.main()
