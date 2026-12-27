"""Synthetic producer identity tests. No provider calls, live logs, or checkout writes."""
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import uuid

ROOT = Path(__file__).resolve().parents[2]
FANOUT = Path(os.environ.get('SIDECAR_FANOUT_MODULE', ROOT / '.claude/tools/sidecar_fanout.py'))
sys.path.insert(0, str(ROOT / '.claude/tools'))
import job_runner
import run_record
spec = importlib.util.spec_from_file_location('identity_fanout', FANOUT)
fanout = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fanout)
CHILD = '11111111-1111-4111-8111-111111111111'


class ProducerIdentityTests(unittest.TestCase):
    def test_verbose_json_array_output_keeps_child_identity_and_usage(self):
        """`-o json` under the user setting `"verbose": true` is an ARRAY of events (live 2026-09-22:
        every launch died in the record writer with AttributeError: 'list' object has no attribute 'get')."""
        raw = json.dumps([{"type": "system", "subtype": "init", "session_id": CHILD},
                          {"type": "assistant", "message": {"content": [{"type": "text", "text": "ok"}]}},
                          {"type": "result", "session_id": CHILD, "usage": {"input_tokens": 3, "output_tokens": 2}}])
        record, _, _ = self.record('parent-fixture', str(uuid.uuid4()), 0, raw=raw)
        self.assertEqual(CHILD, record.get('sessionId'))


    def record(self, parent, launch, rc, raw=None):
        """Two publications of one run, as the runner writes them: the record, the first one, the ledger rows."""
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            path = home / 'run.record.json'
            run = {'rec': str(path), 'model': 'fixture-model', 'rc': str(rc), 'transport': 'fixture',
                   'costmodel': 'plan-quota', 'effort': '', 'label': 'same-label', 'launch_id': launch,
                   'parent_session': parent, 'hs': '', 'hb': '', 'stall': '', 'maxout': '', 'attest_effort': '',
                   'ctxoverride': '', 'ledger': str(home / 'ledger.jsonl'), 'ledger_default': str(home / 'default.jsonl')}
            raw = raw or json.dumps({"type": "result", "session_id": CHILD,
                                     "usage": {"input_tokens": 3, "output_tokens": 2}})
            run_record.write(run, raw)
            first = json.loads(path.read_text())
            run_record.write(run, raw)
            return (json.loads(path.read_text()), first,
                    [json.loads(line) for line in (home / 'ledger.jsonl').read_text().splitlines()])

    def test_failed_record_keeps_parent_launch_and_child_identity(self):
        launch = str(uuid.uuid4())
        record, first, ledger = self.record('parent-fixture', launch, 9)
        self.assertEqual('parent-fixture', record.get('parentSessionId'))
        self.assertEqual(launch, record.get('launchId'))
        self.assertEqual('11111111-1111-4111-8111-111111111111', record.get('sessionId'))
        self.assertEqual(9, record['exitCode'])
        self.assertEqual(record['launchId'], first['launchId'])
        self.assertEqual([launch, launch], [row['launchId'] for row in ledger])

    def test_direct_launch_generates_stable_id_without_guessing_parent(self):
        with patch.dict(os.environ):
            os.environ.pop('SIDECAR_LAUNCH_ID', None)
            launch = job_runner.new_launch_id()
        record, first, _ = self.record('', launch, 0)
        self.assertIsNone(record.get('parentSessionId'))
        self.assertEqual(str(uuid.UUID(record['launchId'])), record['launchId'])
        self.assertEqual(launch, first['launchId'])

    def test_fanout_records_distinct_launch_ids_even_for_failed_jobs(self):
        with tempfile.TemporaryDirectory() as temp:
            calls = []
            def failed(argv, **kwargs):
                calls.append(kwargs.get('env', {}))
                return 9
            planned = [(label, ['fixture'], str(Path(temp) / (label + '.out.json')))
                       for label in ('first', 'second')]
            with patch.object(fanout.subprocess, 'call', side_effect=failed), \
                    patch.object(fanout, 'freeze_fingerprint', return_value=None), \
                    patch.dict(os.environ, {'CLAUDE_CODE_SESSION_ID': 'parent-fixture', 'SIDECAR_LAUNCH_ID': 'stale-inherited'}):
                result = fanout.run_jobs(planned, 1, temp)
            ids = [row.get('SIDECAR_LAUNCH_ID') for row in calls]
            self.assertEqual(2, len(set(ids)))
            self.assertNotIn('stale-inherited', ids)
            for label, call in zip(('first', 'second'), calls):
                self.assertEqual(call['SIDECAR_LAUNCH_ID'], result[label]['launchId'])
                self.assertEqual('parent-fixture', result[label]['parentSessionId'])
                self.assertEqual(9, result[label]['exit'])

    def test_launch_exception_keeps_expected_child_identity(self):
        with tempfile.TemporaryDirectory() as temp, \
                patch.object(fanout.subprocess, 'call', side_effect=OSError('fixture spawn failure')), \
                patch.object(fanout, 'freeze_fingerprint', return_value=None), \
                patch.dict(os.environ, {'CLAUDE_CODE_SESSION_ID': 'parent-fixture'}):
            result = fanout.run_jobs([('job', ['fixture'], str(Path(temp) / 'job.out.json'))], 1, temp)['job']
            self.assertIsNone(result['exit'])
            self.assertEqual('parent-fixture', result.get('parentSessionId'))
            self.assertEqual(str(uuid.UUID(result['launchId'])), result['launchId'])

    def test_inventory_is_written_before_dispatch_and_contains_all_identities(self):
        with tempfile.TemporaryDirectory() as temp:
            calls = []
            events = []
            sync = os.fsync
            def fsync(fd):
                events.append('fsync')
                sync(fd)
            def failed(argv, **kwargs):
                events.append('launch')
                paths = list(Path(temp).glob('*.inventory.json'))
                calls.append((kwargs['env']['SIDECAR_LAUNCH_ID'],
                              [json.loads(p.read_text()) for p in paths]))
                return 9
            planned = [(label, ['fixture'], str(Path(temp) / (label + '.out.json')))
                       for label in ('first', 'second')]
            with patch.object(fanout.subprocess, 'call', side_effect=failed), \
                    patch.object(fanout, 'freeze_fingerprint', return_value=None), \
                    patch.object(fanout.os, 'fsync', side_effect=fsync), \
                    patch.dict(os.environ, {'CLAUDE_CODE_SESSION_ID': 'parent-fixture'}):
                result = fanout.run_jobs(planned, 1, temp)
            self.assertEqual(['fsync', 'launch', 'launch'], events)
            self.assertEqual(2, len(calls))
            inventory_path = next(Path(temp).glob('*.inventory.json'))
            inventory = json.loads(inventory_path.read_text())
            self.assertEqual(1, inventory['schemaVersion'])
            self.assertEqual('parent-fixture', inventory['parentSessionId'])
            self.assertEqual(['first', 'second'], [j['label'] for j in inventory['jobs']])
            self.assertEqual([r['launchId'] for r in result.values()], [j['launchId'] for j in inventory['jobs']])
            self.assertEqual([c[0] for c in calls], [j['launchId'] for j in inventory['jobs']])
            # A row says `final` once its job is over, so no launch sees it on its own row.
            self.assertEqual([True, True], [j.pop('final') for j in inventory['jobs']])
            for n, (_, snapshots) in enumerate(calls):
                self.assertEqual([None] * (2 - n), [j.pop('final', None) for j in snapshots[0]['jobs']][n:])
                self.assertEqual([inventory], snapshots)
            for job in inventory['jobs']:
                self.assertEqual(str(Path(temp) / (job['label'] + '.record.json')), job['recordPath'])
                self.assertEqual(str(inventory_path), result[job['label']]['inventoryPath'])

    def test_inventory_write_failure_launches_zero_jobs(self):
        with tempfile.TemporaryDirectory() as temp, \
                patch.object(fanout.subprocess, 'call') as call, \
                patch.object(fanout, 'open', side_effect=OSError('fixture inventory failure'), create=True):
            with self.assertRaises(RuntimeError) as raised:
                fanout.run_jobs([('job', ['fixture'], str(Path(temp) / 'job.out.json'))], 1, temp)
            self.assertIn('cannot persist sidecar inventory', str(raised.exception))
            call.assert_not_called()

    def test_inventory_fsync_failure_launches_zero_jobs(self):
        with tempfile.TemporaryDirectory() as temp, \
                patch.object(fanout.subprocess, 'call') as call, \
                patch.object(fanout.os, 'fsync', side_effect=OSError('fixture fsync failure')):
            with self.assertRaises(RuntimeError):
                fanout.run_jobs([('job', ['fixture'], str(Path(temp) / 'job.out.json'))], 1, temp)
            call.assert_not_called()

    def test_inventory_collision_does_not_overwrite_or_launch(self):
        with tempfile.TemporaryDirectory() as temp:
            fixed = uuid.uuid4()
            path = Path(temp) / ('fanout-' + str(fixed) + '.inventory.json')
            original = b'{"prior":"immutable fixture"}'
            path.write_bytes(original)
            with patch.object(fanout.uuid, 'uuid4', return_value=fixed), \
                    patch.object(fanout.subprocess, 'call') as call:
                with self.assertRaises(RuntimeError):
                    fanout.run_jobs([('job', ['fixture'], str(Path(temp) / 'job.out.json'))], 1, temp)
                call.assert_not_called()
            self.assertEqual(original, path.read_bytes())

    def test_a_job_whose_machine_pool_is_unavailable_returns_its_error(self):
        import machine_slots
        refused = machine_slots.SlotStoreError('USERPROFILE is missing; refusing a private machine pool')
        with tempfile.TemporaryDirectory() as temp, \
                patch.object(machine_slots, 'proof_environment', side_effect=refused), \
                patch.object(fanout.subprocess, 'call', return_value=0) as call, \
                patch.object(fanout, 'freeze_fingerprint', return_value=None):
            result = fanout.run_jobs([('job', ['fixture'], str(Path(temp) / 'job.out.json'))], 1, temp)
        self.assertIn('job', result)
        self.assertIn('machine slots unavailable', result['job'].get('error') or '')
        call.assert_not_called()

    def test_inventory_unknown_parent_stays_unknown(self):
        with tempfile.TemporaryDirectory() as temp, \
                patch.dict(os.environ, {}, clear=True), \
                patch.object(fanout.subprocess, 'call', return_value=0), \
                patch.object(fanout, 'freeze_fingerprint', return_value=None):
            result = fanout.run_jobs([('job', ['fixture'], str(Path(temp) / 'job.out.json'))], 1, temp)
            inventory = json.loads(Path(result['job']['inventoryPath']).read_text())
            self.assertIsNone(inventory['parentSessionId'])
            self.assertIsNone(result['job']['parentSessionId'])

    def test_previous_record_cannot_be_resumed_by_new_failed_launch(self):
        with tempfile.TemporaryDirectory() as temp, \
                patch.object(fanout.subprocess, 'call', return_value=9), \
                patch.object(fanout, 'freeze_fingerprint', return_value=None):
            path=Path(temp)/'job.record.json'
            path.write_text(json.dumps({'launchId':str(uuid.uuid4()),'sessionId':'old-child'}),encoding='utf-8')
            result=fanout.run_jobs([('job',['fixture'],str(Path(temp)/'job.out.json'))],1,temp)['job']
            self.assertIsNone(result['record'])
            self.assertIsNone(result['resumeWith'])
            self.assertEqual('old-child',json.loads(path.read_text())['sessionId'])

    def test_matching_record_can_be_resumed(self):
        with tempfile.TemporaryDirectory() as temp:
            path=Path(temp)/'job.record.json'
            def failed(argv, **kwargs):
                path.write_text(json.dumps({'launchId':kwargs['env']['SIDECAR_LAUNCH_ID'],
                    'parentSessionId':kwargs['env'].get('CLAUDE_CODE_SESSION_ID'), 'sessionId':'current-child'}),encoding='utf-8')
                return 9
            with patch.object(fanout.subprocess,'call',side_effect=failed), \
                    patch.object(fanout,'freeze_fingerprint',return_value=None):
                result=fanout.run_jobs([('job',['fixture'],str(Path(temp)/'job.out.json'))],1,temp)['job']
            self.assertEqual(str(path),result['record'])
            self.assertEqual('current-child',result['resumeWith'])

    def test_empty_planned_list_does_not_create_inventory(self):
        with tempfile.TemporaryDirectory() as temp:
            self.assertEqual({}, fanout.run_jobs([], 1, temp))
            self.assertEqual([], list(Path(temp).glob('*.inventory.json')))

    def test_repeated_calls_get_distinct_inventory_files(self):
        with tempfile.TemporaryDirectory() as temp, \
                patch.object(fanout.subprocess, 'call', return_value=0), \
                patch.object(fanout, 'freeze_fingerprint', return_value=None):
            planned = [('job', ['fixture'], str(Path(temp) / 'job.out.json'))]
            first = fanout.run_jobs(planned, 1, temp)
            second = fanout.run_jobs(planned, 1, temp)
            self.assertNotEqual(first['job']['inventoryPath'], second['job']['inventoryPath'])
            self.assertEqual(2, len(list(Path(temp).glob('*.inventory.json'))))


if __name__ == '__main__':
    unittest.main()
