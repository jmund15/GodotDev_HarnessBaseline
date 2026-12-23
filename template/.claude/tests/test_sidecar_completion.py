#!/usr/bin/env python3
"""Per-record checked output, source identity, and completion ordering."""
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

TOOLS = Path(__file__).resolve().parents[1] / 'tools'
sys.path.insert(0, str(TOOLS))


class Completion(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='sidecar_checked_')
        self.root = Path(self.tmp.name)
        (self.root / 'source.txt').write_text('the true quote\n', encoding='utf-8')

    def tearDown(self):
        self.tmp.cleanup()

    def module(self):
        self.assertTrue((TOOLS / 'sidecar_completion.py').is_file(), 'host completion checker is missing')
        import sidecar_completion
        return sidecar_completion

    def rows(self):
        return [{'id': 'C1', 'confidence': 'verified', 'evidence': [{'file': 'source.txt', 'quote': quote}]}
                for quote in ('the true quote', 'fabricated quote')]

    def raw(self, record):
        raw = json.dumps({'type': 'result', 'result': '```claims\n' + '\n'.join(map(json.dumps, self.rows())) + '\n```'})
        Path(str(record) + '.out').write_text(raw, encoding='utf-8')
        return raw

    def test_direct_distinct_records_raw_unchanged(self):
        mod = self.module()
        for name in ('first', 'second'):
            record = self.root / (name + '.record.json')
            raw = self.raw(record)
            self.assertEqual(mod.complete_record(record, root=self.root), 1)
            checked = json.loads(Path(str(record) + '.claims.json').read_text())
            self.assertEqual([r['verdict'] for r in checked['claims']], ['VERIFIED', 'UNVERIFIED'])
            self.assertEqual([r['sourceKey'] for r in checked['claims']], [name + '.record#1', name + '.record#2'])
            self.assertEqual(checked['claims'][1]['confidence'], 'unverified')
            self.assertEqual(Path(str(record) + '.out').read_text(), raw)
            self.assertTrue(Path(str(record) + '.post_check.json').is_file())

    def test_structured_overlaps_result_is_checked_not_passed_empty(self):
        """The worklog sidecar returns `{overlaps, checked}` JSON: every cite is checked, `checked` included."""
        mod = self.module()
        record = self.root / 'worklog.record.json'
        cite = lambda quote: [{'file': 'source.txt', 'quote': quote}]
        result = {'overlaps': [{'title': 'real', 'evidence': cite('the true quote')},
                               {'title': 'planted', 'evidence': cite('fabricated quote')}],
                  'checked': {'indexRead': True, 'stoppedAt': 'verified-overlaps', 'evidence': cite('the true quote')}}
        Path(str(record) + '.out').write_text(json.dumps({'type': 'result', 'result': json.dumps(result)}), encoding='utf-8')
        self.assertEqual(mod.complete_record(record, root=self.root), 1)
        checked = json.loads(Path(str(record) + '.claims.json').read_text())
        self.assertEqual(checked['verification']['verdicts'], {
            'worklog.record#1': 'VERIFIED', 'worklog.record#2': 'UNVERIFIED', 'worklog.record#checked': 'VERIFIED'})

    def test_json_fenced_claims_object_is_checked_not_passed_empty(self):
        """Shape cut from a live explore lens: the whole `{"claims": [...]}` answer inside one ```json fence."""
        mod = self.module()
        record = self.root / 'fenced.record.json'
        text = '```json\n' + json.dumps({'claims': self.rows()}, indent=2) + '\n```\n\n- **Coverage.** prose after it\n'
        Path(str(record) + '.out').write_text(json.dumps({'type': 'result', 'result': text}), encoding='utf-8')
        self.assertEqual(mod.complete_record(record, root=self.root), 1)
        checked = json.loads(Path(str(record) + '.claims.json').read_text())
        self.assertEqual([r['verdict'] for r in checked['claims']], ['VERIFIED', 'UNVERIFIED'])

    def test_non_claim_json_keeps_answer_without_checker(self):
        mod = self.module()
        record = self.root / 'plain.json'
        Path(str(record) + '.out').write_text(json.dumps({'result': {'answer': 'a document'}}))
        with patch.object(mod.post_check, 'main') as check:
            self.assertEqual(mod.complete_record(record, root=self.root), 0)
            check.assert_not_called()
        checked = json.loads(Path(str(record) + '.claims.json').read_text())
        self.assertEqual(json.loads(checked['result']), {'answer': 'a document'})

    def test_unchecked_direct_and_inconsistent_pass_never_pass(self):
        mod = self.module()
        record = self.root / 'unchecked.json'
        Path(str(record) + '.out').write_text(json.dumps({'result': {'claims': [
            {'evidence': []}]}}))
        self.assertEqual(mod.complete_record(record, root=self.root), 1)
        body = json.loads(Path(str(record) + '.claims.json').read_text())
        self.assertEqual(body['verification']['status'], 'fail')
        report = self.root / 'bad-report.json'
        mod.post_check._write(report, dict(status='pass', counts=dict(VERIFIED=0, UNVERIFIED=0, UNCHECKED=1),
                                          verdicts={'x': {'verdict': 'UNCHECKED'}}, errors=[]))
        body = mod.publish([{'id': 'x'}], report, self.root / 'published.json')
        self.assertEqual(body['verification']['status'], 'unavailable')

    def test_command_once(self):
        mod = self.module()
        record = self.root / 'cmd.json'
        Path(str(record) + '.out').write_text(json.dumps({'result': {'claims': [
            {'evidence': [{'command': 'git status --short', 'output': 'M source.txt'}]}]}}))
        import verify_claims
        with patch.object(verify_claims, '_run_git', return_value=(0, 'M source.txt', '')) as run:
            self.assertEqual(mod.complete_record(record, root=self.root), 0)
            self.assertEqual(run.call_count, 1)

    def test_missing_and_unreadable_report_unchecked(self):
        mod = self.module()
        for corrupt in (False, True):
            record = self.root / ('bad' + str(corrupt) + '.json')
            self.raw(record)
            def absent(argv):
                if corrupt:
                    Path(argv[argv.index('--out') + 1]).write_text('{')
                return 0
            with patch.object(mod.post_check, 'main', side_effect=absent):
                self.assertEqual(mod.complete_record(record, root=self.root), 1)
            checked = json.loads(Path(str(record) + '.claims.json').read_text())
            self.assertEqual(checked['verification']['status'], 'unavailable')
            self.assertEqual(checked['verification']['counts']['UNCHECKED'], 2)
            self.assertTrue(all(r['verdict'] == 'UNCHECKED' for r in checked['claims']))

    def test_a_run_its_fanout_checks_is_not_checked_again(self):
        """The fan-out names the one launch whose claims it checks itself; a launch nested under it checks its own."""
        import job_runner
        for owner in (None, 'mine', 'outer-launch'):
            record = self.root / ('run-%s.json' % owner)
            self.raw(record)
            job = SimpleNamespace(claims_checked=False, launch_id='mine', record=str(record), workdir=str(self.root))
            env = {} if owner is None else {'SIDECAR_CHECK_OWNER': owner}
            with patch.dict(os.environ, env):
                if owner is None:
                    os.environ.pop('SIDECAR_CHECK_OWNER', None)
                job_runner.check_claims(job, None)
            self.assertEqual(Path(str(record) + '.claims.json').is_file(), owner != 'mine', owner)

def live_record(record, progress):
    import hashlib
    record = Path(record)
    raw = Path(str(record) + '.out').read_bytes()
    assert raw == Path(progress).read_bytes().rstrip(b'\r\n'), 'raw capture differs from pre-check progress'
    checked_path = Path(str(record) + '.claims.json')
    checked = json.loads(checked_path.read_text())
    assert checked['verification']['counts'] == {'VERIFIED': 1, 'UNVERIFIED': 1, 'UNCHECKED': 0}
    assert [(c['verdict'], c['confidence']) for c in checked['claims']] == [
        ('VERIFIED', 'verified'), ('UNVERIFIED', 'unverified')]
    assert checked_path.stat().st_mtime_ns <= record.stat().st_mtime_ns
    assert checked_path.stat().st_mtime_ns <= Path(str(record) + '.exit').stat().st_mtime_ns
    assert Path(str(record) + '.post_check.json').is_file()
    print('PASS live direct: VERIFIED=1 UNVERIFIED=1 UNCHECKED=0; checked before record/exit; raw unchanged ' +
          hashlib.sha256(raw).hexdigest())


if __name__ == '__main__':
    if len(sys.argv) == 4 and sys.argv[1] == '--live-record':
        live_record(sys.argv[2], sys.argv[3])
    else:
        unittest.main()
