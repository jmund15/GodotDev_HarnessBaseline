#!/usr/bin/env python3
"""Executed review-preparation conformance cases."""
import atexit
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import review_result
import dispatch_size
import lens_briefs
sys.path.insert(0, str(Path(__file__).resolve().parent))

# Every repository here is planted in temp (the child JS proof plants its own), so the process starts in
# an empty temp folder: no git command runs with this checkout as its directory.
_HERE = Path.cwd()
_CWD = tempfile.mkdtemp(prefix='conformance_j4_cwd_')
os.chdir(_CWD)
atexit.register(lambda: (os.chdir(_HERE), shutil.rmtree(_CWD, ignore_errors=True)))


class ReviewPreparation(unittest.TestCase):
    def test_native_fold_preparation(self):
        proof = Path(__file__).with_name('review_fanout_spill_test.js')
        result = subprocess.run(['node', str(proof)], capture_output=True, text=True, encoding='utf-8')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_unicode_reading_uses_decoded_characters(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            text = '漢🙂é' * 1000
            (root / 'subject.md').write_text(text, encoding='utf-8')
            for job in ({'prompt': text}, {'mustRead': [{'path': 'subject.md', 'lines': 1}]},
                        {'contextFiles': ['subject.md']}):
                with self.subTest(job=list(job)):
                    row = dispatch_size.dispatch_size([job], root)['perJob'][0]
                    self.assertEqual(row['tokens'], 1200)
                    self.assertEqual(row['bytes'], len(text.encode('utf-8')))
                    self.assertEqual(row['characters'], len(text))
            row = dispatch_size.dispatch_size([{'prompt': '`subject.md`'}], root)['perJob'][0]
            self.assertEqual(row['namedCharacters'], len(text))
            self.assertEqual(row['namedKb'], round(len(text.encode('utf-8')) / 1024))
            context = root / 'context.md'
            context.write_text('', encoding='utf-8')
            with mock.patch.dict(os.environ, {'SIDECAR_LEDGER_PATH': str(root / 'no_ledger.jsonl')}), \
                    mock.patch.object(dispatch_size.model_registry, 'resolve', return_value={}), \
                    mock.patch.object(dispatch_size.model_registry, 'compaction_point', return_value=(1300, 'fixture')):
                arguments = dict(key='unicode', token='fixture', body='', context_path=str(context),
                                 entries=[{'path': str(root / 'subject.md'), 'lines': 1}], data={})
                self.assertIsNone(lens_briefs.seat_overage(**arguments))
                arguments['body'] = 'x' * 3000
                self.assertIn('over by', lens_briefs.seat_overage(**arguments))

    def test_sidecar_requires_must_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            context = Path(tmp) / 'context.md'
            context.write_text('subject\n', encoding='utf-8')
            job = {'label': 'seat', 'kind': 'reviewer', 'mandates': ['lens'],
                   'contextFiles': [str(context)]}
            for value in ('omitted', None, [], [{'path': 'subject', 'lines': True}]):
                candidate = dict(job)
                if value != 'omitted':
                    candidate['mustRead'] = value
                with self.subTest(value=value), self.assertRaisesRegex(ValueError, 'mustRead.*non-empty'):
                    review_result.validate_review_jobs([candidate])
            job['mustRead'] = [{'path': 'subject', 'lines': 0}]
            review_result.validate_review_jobs([job])


if __name__ == '__main__':
    unittest.main()
