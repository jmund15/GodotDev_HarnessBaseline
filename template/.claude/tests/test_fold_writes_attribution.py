"""A fold's change is what the fold's own tool calls wrote, not what differs on a checkout other jobs write to."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import fold_check

ROW = {'id': 'F1', 'action': 'ASK', 'category': 'bug', 'critical': False, 'file': 'a.md:1',
       'description': 'd', 'rationale': 'r'}
DEFERRED = {'applied': [], 'deferred': [{'id': 'F1', 'reason': 'ASK'}], 'changedPaths': []}


def call(name, **given):
    return {'type': 'assistant', 'message': {'content': [{'type': 'tool_use', 'id': 'x', 'name': name, 'input': given}]}}


class Fixture:
    def __init__(self, test):
        self.tmp = tempfile.TemporaryDirectory()
        test.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / 'repo'
        self.root.mkdir()
        subprocess.run(['git', '-C', str(self.root), 'init', '-q'], check=True)
        for name in ('a.md', 'b.py', 'c.md'):
            (self.root / name).write_text(f'{name} original\n', encoding='utf-8')
        subprocess.run(['git', '-C', str(self.root), 'add', '.'], check=True)
        self.files = ['a.md', 'b.py', 'c.md']
        self.snapshot = fold_check.snapshot_blobs(self.root, self.files)

    def stream(self, *events):
        path = Path(self.tmp.name) / 'fold.out.json'
        path.write_text('\n'.join(json.dumps(e) for e in events) + '\n', encoding='utf-8')
        return str(path)

    def failures(self, calls=None, digest=DEFERRED):
        subject = fold_check.Subject(self.root, self.files, self.snapshot)
        job = {'subject': subject, 'digestValue': digest}
        if calls:
            job['calls'] = calls
        failures = []
        fold_check.check_job(job, [dict(ROW)], {}, failures)
        return subject, failures

    def edit(self, name, text='someone else wrote this\n'):
        (self.root / name).write_text(text, encoding='utf-8')


def out_of_subject(failures):
    return [f for f in failures if f['kind'] == 'fold-out-of-subject']


class ConcurrentWriter(unittest.TestCase):
    def test_concurrent_edit_of_a_subject_file_is_not_the_folds_change(self):
        fx = Fixture(self)
        calls = fx.stream(call('Read', file_path=str(fx.root / 'a.md')),
                          call('Write', file_path=str(fx.root / '.claude' / 'scratch' / 'digest.json')))
        fx.edit('b.py')
        subject, failures = fx.failures(calls)
        self.assertEqual(out_of_subject(failures), [])
        self.assertEqual(subject.change_set(), [])
        self.assertEqual(subject.concurrent_changes(), ['b.py'])

    def test_without_a_record_the_disk_diff_stays_and_the_failure_names_the_limit(self):
        fx = Fixture(self)
        fx.edit('b.py')
        _, failures = fx.failures()
        found = out_of_subject(failures)
        self.assertEqual(len(found), 1)
        self.assertIn('b.py', found[0]['detail'])
        self.assertIn('concurrent', found[0]['detail'])

    def test_a_missing_record_file_falls_back_to_the_disk_diff(self):
        fx = Fixture(self)
        fx.edit('b.py')
        _, failures = fx.failures(str(fx.root / 'no-such-stream.json'))
        self.assertIn('concurrent', out_of_subject(failures)[0]['detail'])

    def test_a_bash_call_makes_the_record_incomplete_and_the_disk_diff_stays(self):
        fx = Fixture(self)
        calls = fx.stream(call('Read', file_path='a.md'), call('Bash', command='ls'))
        fx.edit('b.py')
        _, failures = fx.failures(calls)
        found = out_of_subject(failures)
        self.assertEqual(len(found), 1)
        self.assertIn('Bash', found[0]['detail'])


class FoldWritesStillFail(unittest.TestCase):
    def test_a_fold_write_to_a_non_text_subject_file_fails(self):
        fx = Fixture(self)
        calls = fx.stream(call('Write', file_path=str(fx.root / 'b.py')))
        fx.edit('b.py', 'the fold wrote this\n')
        _, failures = fx.failures(calls)
        found = out_of_subject(failures)
        self.assertEqual(len(found), 1)
        self.assertIn('b.py', found[0]['detail'])

    def test_a_fold_write_outside_the_subject_fails_though_the_digest_claims_nothing(self):
        fx = Fixture(self)
        calls = fx.stream(call('Edit', file_path=str(fx.root / 'other.py'), old_string='x', new_string='y'))
        _, failures = fx.failures(calls)
        found = out_of_subject(failures)
        self.assertEqual(len(found), 1)
        self.assertIn('other.py', found[0]['detail'])

    def test_a_fold_write_under_scratch_is_the_folds_own_space(self):
        fx = Fixture(self)
        calls = fx.stream(call('Write', file_path=str(fx.root / '.claude' / 'scratch' / 'notes.md')))
        _, failures = fx.failures(calls)
        self.assertEqual(out_of_subject(failures), [])

    def test_the_folds_text_edit_counts_and_a_concurrent_edit_beside_it_does_not(self):
        fx = Fixture(self)
        calls = fx.stream(call('Edit', file_path=str(fx.root / 'a.md'), old_string='a.md', new_string='A.md'))
        fx.edit('a.md', 'A.md original\n')
        fx.edit('c.md')
        subject, failures = fx.failures(calls)
        self.assertEqual(subject.change_set(), ['a.md'])
        self.assertEqual(subject.concurrent_changes(), ['c.md'])
        self.assertEqual(out_of_subject(failures), [])


class RouteRecords(unittest.TestCase):
    def test_native_fold_job_names_its_agent_transcript(self):
        fx = Fixture(self)
        run = Path(fx.tmp.name) / 'run'
        run.mkdir()
        prompt = '\n'.join([fold_check._FOLD_PROMPT, f'Root: {fx.root}', 'Snapshot: snap.json', 'Files: a.md, b.py, c.md',
                            'CONSOLIDATED FINDINGS (1 ids: F1):', json.dumps([ROW])])
        (run / 'snap.json').write_text(json.dumps(fx.snapshot), encoding='utf-8')
        prompt = prompt.replace('Snapshot: snap.json', f'Snapshot: {run / "snap.json"}')
        (run / 'journal.jsonl').write_text(json.dumps({'type': 'result', 'agentId': 'a1', 'result': DEFERRED}) + '\n',
                                           encoding='utf-8')
        (run / 'agent-a1.jsonl').write_text(json.dumps({'type': 'user', 'message': {'content': prompt}}) + '\n',
                                            encoding='utf-8')
        jobs = fold_check.workflow_jobs(run)
        self.assertEqual(Path(jobs[0]['calls']), run / 'agent-a1.jsonl')

    def test_sidecar_fold_job_names_the_launchers_stdout_beside_its_digest(self):
        import fold_writes
        out = Path('out')
        entry = {'digest': str(out / 'review-fold-1_digest.json'),
                 'foldActor': {'run': str(out / 'review-fold-1.record.json'), 'label': 'review-fold-1',
                               'source': 'sidecar'}}
        self.assertEqual(Path(fold_writes.sidecar_stdout(entry)), out / 'review-fold-1.out.json')
        self.assertIsNone(fold_writes.sidecar_stdout({'digest': str(out / 'd.json')}))

    def sidecar_run(self, fx, stream_events, stdout_events, pointer=False):
        """A fold's out dir the way a launcher leaves it: `-P` stream, stdout and the entry that names them."""
        import fold_writes
        out = Path(fx.tmp.name) / 'out'
        out.mkdir()
        rows = lambda events: '\n'.join(json.dumps(e) for e in events) + '\n'
        (out / 'review-fold-1.out.json').write_text(rows(stdout_events), encoding='utf-8')
        if pointer:
            (out / 'review-fold-1.stream').write_text(json.dumps({'seeAlso': 'review-fold-1.out.json'}), encoding='utf-8')
        elif stream_events is not None:
            (out / 'review-fold-1.stream').write_text(rows(stream_events), encoding='utf-8')
        entry = {'digest': str(out / 'review-fold-1_digest.json'),
                 'foldActor': {'run': str(out / 'review-fold-1.record.json'), 'label': 'review-fold-1',
                               'source': 'sidecar'}}
        return fold_writes.sidecar_stdout(entry)

    def test_a_resumed_fold_is_attributed_from_every_segment_not_the_last(self):
        fx = Fixture(self)
        first = [call('Edit', file_path=str(fx.root / 'other.py'), old_string='x', new_string='y')]
        last = [call('Read', file_path=str(fx.root / 'a.md'))]
        record = self.sidecar_run(fx, first + last, last)
        _, failures = fx.failures(record)
        found = out_of_subject(failures)
        self.assertEqual(len(found), 1)
        self.assertIn('other.py', found[0]['detail'])

    def test_a_finished_run_whose_stream_was_bounded_reads_its_stdout(self):
        fx = Fixture(self)
        record = self.sidecar_run(fx, None, [call('Edit', file_path=str(fx.root / 'other.py'),
                                                   old_string='x', new_string='y')], pointer=True)
        _, failures = fx.failures(record)
        self.assertIn('other.py', out_of_subject(failures)[0]['detail'])

    def test_a_run_with_no_progress_stream_reads_its_stdout(self):
        fx = Fixture(self)
        record = self.sidecar_run(fx, None, [call('Read', file_path=str(fx.root / 'a.md'))])
        fx.edit('b.py')
        subject, failures = fx.failures(record)
        self.assertEqual(out_of_subject(failures), [])
        self.assertEqual(subject.concurrent_changes(), ['b.py'])

    def test_an_unreadable_segment_keeps_the_disk_diff_and_names_the_limit(self):
        fx = Fixture(self)
        record = self.sidecar_run(fx, [call('Read', file_path=str(fx.root / 'a.md')), call('Bash', command='ls')],
                                  [call('Read', file_path=str(fx.root / 'a.md'))])
        fx.edit('b.py')
        _, failures = fx.failures(record)
        found = out_of_subject(failures)
        self.assertEqual(len(found), 1)
        self.assertIn('Bash', found[0]['detail'])


class StreamReader(unittest.TestCase):
    def test_reads_write_paths_from_a_stream_json_and_a_transcript_alike(self):
        import fold_writes
        with tempfile.TemporaryDirectory() as tmp:
            stream = Path(tmp) / 's.json'
            events = [{'type': 'system'}, call('Read', file_path='r.md'), call('MultiEdit', file_path='m.md'),
                      call('NotebookEdit', notebook_path='n.ipynb'), {'type': 'result'}]
            stream.write_text('\n'.join(json.dumps(e) for e in events) + '\n', encoding='utf-8')
            written, why = fold_writes.written_paths(str(stream))
            self.assertEqual(written, ['m.md', 'n.ipynb'])
            self.assertIsNone(why)

    def test_a_stream_with_no_tool_call_is_not_a_record(self):
        import fold_writes
        with tempfile.TemporaryDirectory() as tmp:
            stream = Path(tmp) / 's.json'
            stream.write_text(json.dumps({'type': 'result', 'result': 'done'}) + '\n', encoding='utf-8')
            written, why = fold_writes.written_paths(str(stream))
            self.assertIsNone(written)
            self.assertIn('no tool call', why)


if __name__ == '__main__':
    unittest.main()
