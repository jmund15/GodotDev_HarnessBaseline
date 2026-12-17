"""Tracer journal lookup and report shape, using the live review journal's event layout."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / '.claude/tools'))
import post_check
import session_digest


class TracerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.project = Path(self.tmp.name)
        self.run = self.project / 'session/subagents/workflows/wf_tracer'
        self.run.mkdir(parents=True)
        events = [json.loads(line) for line in (ROOT / '.claude/tests/fixtures/evidence/review/journal.jsonl').read_text(encoding='utf-8').splitlines()]
        self.start = next(e for e in events if e.get('type') == 'started')
        self.evidence = self.project / 'source.txt'
        self.evidence.write_text('The tracer reads a journal.\n', encoding='utf-8')
        self.rows = [dict(id='true', confidence='verified', evidence=[dict(file=str(self.evidence), quote='The tracer reads a journal.')]),
                     dict(id='false', confidence='verified', evidence=[dict(file=str(self.evidence), quote='A fabricated sentence.')]),
                     dict(id='empty', confidence='verified', evidence=[])]
        self.out = self.project / 'report.json'

    def plant(self, text=None):
        start = dict(self.start, agentId='producer', label='tracer')
        result = dict(type='result', key=start['key'], agentId='producer', result=text if text is not None else '```claims\n' + '\n'.join(map(json.dumps, self.rows)) + '\n```')
        verifier = dict(self.start, agentId='verifier', label='verify-test')
        (self.run / 'journal.jsonl').write_text('\n'.join(map(json.dumps, [start, result, verifier])) + '\n', encoding='utf-8')

    def invoke(self):
        with mock.patch.object(session_digest, 'projects_dir', return_value=self.project):
            return post_check.main(['claims', '--run-label', 'verify-test', '--out', str(self.out)])

    def test_live_label_finds_running_verifier_and_checks_all_items(self):
        self.plant()
        self.assertEqual(self.invoke(), 1)
        report = json.loads(self.out.read_text(encoding='utf-8'))
        self.assertEqual(report['counts'], dict(VERIFIED=1, UNVERIFIED=1, UNCHECKED=1))
        self.assertEqual([report['verdicts'][key]['verdict'] for key in ['true', 'false', 'empty']], ['VERIFIED', 'UNVERIFIED', 'UNCHECKED'])
        self.assertEqual(report['errors'], [])

    def test_missing_label_writes_unavailable(self):
        self.assertEqual(self.invoke(), 2)
        self.assertEqual(json.loads(self.out.read_text(encoding='utf-8'))['status'], 'unavailable')

    def test_malformed_block_is_incomplete(self):
        self.plant('```claims\nnot JSON\n```')
        self.assertEqual(self.invoke(), 1)
        report = json.loads(self.out.read_text(encoding='utf-8'))
        self.assertEqual(report['status'], 'fail')
        self.assertTrue(report['errors'])

    def test_report_directory_is_created_when_the_run_wrote_no_spill(self):
        # Live run (a) wf_d2be65d1-82f: an inline-return job leaves spillDir uncreated.
        self.plant()
        self.out = self.project / 'never_created/spill/report.json'
        self.assertEqual(self.invoke(), 1)
        self.assertEqual(json.loads(self.out.read_text(encoding='utf-8'))['counts']['UNVERIFIED'], 1)

    def test_directory_result_sidecar_and_spill_share_the_tracer_report(self):
        self.plant()
        result = self.project / 'result.json'
        result.write_text(json.dumps({'claims': self.rows}), encoding='utf-8')
        sidecar = self.project / 'sidecar'
        sidecar.mkdir()
        (sidecar / 'tracer.out.json').write_text('{}', encoding='utf-8')
        text = '```findings\n' + '\n'.join(map(json.dumps, self.rows)) + '\n```'
        (sidecar / 'tracer.md').write_text(text, encoding='utf-8')
        for flags in (['--workflow-dir', str(self.run)], ['--result', str(result)],
                      ['--sidecar-dir', str(sidecar)]):
            with self.subTest(flags=flags):
                self.assertEqual(post_check.main(['claims', *flags, '--out', str(self.out)]), 1)
                report = json.loads(self.out.read_text(encoding='utf-8'))
                self.assertEqual(report['counts'], dict(VERIFIED=1, UNVERIFIED=1, UNCHECKED=1))
                self.assertEqual(report['verdicts']['true']['verdict'], 'VERIFIED')
        self.plant('Read the spill deliverable.')
        self.assertEqual(post_check.main(['claims', '--workflow-dir', str(self.run), '--spill-dir',
                                         str(sidecar), '--out', str(self.out)]), 1)
        self.assertEqual(json.loads(self.out.read_text(encoding='utf-8'))['counts']['VERIFIED'], 1)

    def test_a_structured_seat_result_is_read_in_place_beside_a_spill_file_with_no_block(self):
        # A dispatch seat that returns `{findings: [...]}` also leaves prose in its spill file; the prose is no claims.
        self.plant({'findings': self.rows[:1]})
        spill = self.project / 'spill'
        spill.mkdir()
        (spill / 'tracer.md').write_text('The seat wrote notes and no block.', encoding='utf-8')
        self.assertEqual(post_check.main(['claims', '--workflow-dir', str(self.run), '--spill-dir', str(spill),
                                         '--out', str(self.out)]), 0)
        report = json.loads(self.out.read_text(encoding='utf-8'))
        self.assertEqual((report['counts']['VERIFIED'], report['errors']), (1, []))

    def test_explore_keys_keep_the_original_lens_and_zero_based_array_index(self):
        claims = [dict(subject='s', polarity='exists', claim='c', bearing='context',
                       confidence='verified', evidence=row['evidence']) for row in self.rows[:2]]
        start = dict(self.start, agentId='producer', label='explore:lens', phase='Explore')
        result = dict(type='result', key=start['key'], agentId='producer', result={
            'claims': [None, *claims], 'checked': {'toolsUsed': ['Read:source.txt'],
            'stoppedAt': 'exhausted-leads', 'basis': 'read'}})
        (self.run / 'journal.jsonl').write_text('\n'.join(map(json.dumps, [start, result])), encoding='utf-8')
        self.assertEqual(post_check.main(['claims', '--workflow-dir', str(self.run), '--out', str(self.out)]), 1)
        report = json.loads(self.out.read_text(encoding='utf-8'))
        self.assertEqual(set(report['verdicts']), {'lens#1', 'lens#2'})
        self.assertEqual(report['verdicts']['lens#1']['verdict'], 'VERIFIED')
        self.assertEqual(report['verdicts']['lens#2']['verdict'], 'UNVERIFIED')
        self.assertTrue(report['errors'])

    def test_live_explore_verifier_is_not_a_missing_source_lens(self):
        claim = dict(subject='s', polarity='exists', claim='c', bearing='context',
                     confidence='verified', evidence=self.rows[0]['evidence'])
        start = dict(self.start, agentId='producer', label='explore:lens', phase='Explore')
        result = dict(type='result', key=start['key'], agentId='producer', result={
            'claims': [claim], 'checked': {'toolsUsed': ['Read:source.txt'],
            'stoppedAt': 'exhausted-leads', 'basis': 'read'}})
        verifier = dict(self.start, key='verifier', agentId='verifier', label='verify-test', phase='Verify')
        (self.run / 'journal.jsonl').write_text('\n'.join(map(json.dumps, [start, result, verifier])), encoding='utf-8')
        self.assertEqual(self.invoke(), 0)
        self.assertEqual(json.loads(self.out.read_text(encoding='utf-8'))['verdicts']['lens#0']['verdict'], 'VERIFIED')

    def test_a_failed_producing_job_keeps_the_source_incomplete(self):
        self.plant('```claims\n' + json.dumps(self.rows[0]) + '\n```')
        with (self.run / 'journal.jsonl').open('a', encoding='utf-8') as stream:
            stream.write('\n'.join(map(json.dumps, [dict(self.start, key='failed-job', agentId='failed-job',
                label='other-producer', phase='Dispatch'), dict(type='failed', key='failed-job', agentId='failed-job')])) + '\n')
        self.assertEqual(self.invoke(), 1)
        report = json.loads(self.out.read_text(encoding='utf-8'))
        self.assertEqual(report['counts']['VERIFIED'], 1)
        self.assertTrue(report['errors'])

    def test_root_and_missing_directory(self):
        result = self.project / 'result.json'
        result.write_text(json.dumps({'claims': [dict(id='root-only', evidence=[dict(
            file='source.txt:1', quote='The tracer reads a journal.')])]}), encoding='utf-8')
        self.assertEqual(post_check.main(['claims', '--result', str(result), '--root', str(self.project),
                                         '--out', str(self.out)]), 0)
        for mode in ('claims', 'review'):
            self.assertEqual(post_check.main([mode, '--workflow-dir', str(self.project / 'missing'),
                                             '--out', str(self.out)]), 2)
            report = json.loads(self.out.read_text(encoding='utf-8'))
            self.assertEqual(report['status'], 'unavailable')
            self.assertTrue(report['errors'])

    def plant_other_run(self, finished):
        # A second run whose verifier carries the same deterministic label (same claim keys).
        other = self.project / 'session/subagents/workflows/wf_other'
        other.mkdir(parents=True)
        verifier = dict(self.start, agentId='old-verifier', label='verify-test', key='old-key')
        events = [verifier] + ([dict(type='result', key='old-key', agentId='old-verifier', result='{}')] if finished else [])
        (other / 'journal.jsonl').write_text('\n'.join(map(json.dumps, events)) + '\n', encoding='utf-8')

    def test_a_finished_run_with_the_same_label_does_not_hide_the_live_one(self):
        # Live run (a) wf_ee16cf0f-19b: an earlier run with the same claim keys matched too.
        self.plant()
        self.plant_other_run(finished=True)
        self.assertEqual(self.invoke(), 1)
        self.assertEqual(json.loads(self.out.read_text(encoding='utf-8'))['counts'], dict(VERIFIED=1, UNVERIFIED=1, UNCHECKED=1))

    def test_two_live_verifiers_with_one_label_stay_unavailable(self):
        self.plant()
        self.plant_other_run(finished=False)
        self.assertEqual(self.invoke(), 2)
        self.assertEqual(json.loads(self.out.read_text(encoding='utf-8'))['status'], 'unavailable')

    def test_findings_fence_uses_the_same_contract(self):
        self.plant('```findings\n' + json.dumps(self.rows[0]) + '\n```')
        self.assertEqual(self.invoke(), 0)
        self.assertEqual(json.loads(self.out.read_text(encoding='utf-8'))['counts']['VERIFIED'], 1)


if __name__ == '__main__':
    unittest.main()
