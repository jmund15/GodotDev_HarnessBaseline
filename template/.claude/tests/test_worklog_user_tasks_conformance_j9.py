"""Executed J9 state/tool contracts; fixtures never expose User-Tasks bodies."""
import contextlib
import importlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

CLAUDE = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(CLAUDE / d) for d in ('hooks', 'tools', 'scripts')]
import harness_edit_skill_reminder as reminder
import session_digest
import task_record


class Contracts(unittest.TestCase):
    def test_S08_notes_independent_of_latch_and_scope(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, HARNESS_HOOK_STATE_DIR=tmp), \
                patch.object(reminder, 'EDIT_NOTES', {'rules/noted.md': 'NOTE-secret', 'data.json': 'DATA-note', 'C:/repo/Game/data.json': 'GAME-note'}, create=True):
            from _hook_state import mark_skill_in_context
            mark_skill_in_context('j9notes', 'instruction_quality')
            event = {'tool_name': 'Edit', 'session_id': 'j9notes', 'tool_input': {'file_path': 'C:/repo/.claude/rules/other.md'}}
            reminder.process(event)
            for path, note in [('rules/noted.md', 'NOTE-secret'), ('data.json', 'DATA-note')]:
                event['tool_input']['file_path'] = 'C:/repo/.claude/' + path
                self.assertIn(note, (reminder.process(event) or {}).get('context', ''))
                self.assertNotIn(note, (reminder.process(event) or {}).get('context', ''))
            event['tool_input']['file_path'] = 'C:/repo/Game/data.json'
            self.assertIn('GAME-note', (reminder.process(event) or {}).get('context', ''))


    def test_S13_lookup_and_render_failures_visible(self):
        with patch.object(task_record, 'active', side_effect=OSError('missing')):
            self.assertIn('unavailable', session_digest.task_record_block('s', '.').lower())
        with patch.object(task_record, 'active', return_value={'task_id': 't'}), patch.object(task_record, 'render_block', side_effect=ValueError('broken')):
            self.assertIn('unavailable', session_digest.task_record_block('s', '.').lower())
        with patch.object(task_record, 'active', return_value={'task_id': 't'}), patch.object(task_record, 'render_block', return_value=''):
            self.assertIn('unavailable', session_digest.task_record_block('s', '.').lower())
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, HARNESS_TASK_RECORD_DIR=tmp):
            (Path(tmp)/'broken.json').write_text('not json')
            self.assertIn('unavailable', session_digest.task_record_block('s', '.').lower())
        with patch.object(task_record, 'active', return_value=None):
            self.assertEqual('', session_digest.task_record_block('s', '.'))


    def test_V50_namespace_and_attribute_coverage(self):
        import test_suite_gate_coverage_guard as coverage
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); tests = root/'Tests/Logic'; tests.mkdir(parents=True)
            suite = tests/'Wrong.cs'
            with patch.object(coverage, 'REPO', root), patch.object(coverage, 'declared_filters', return_value={'Logic', 'Integration', 'Sanity'}):
                suite.write_text('namespace Tests.Uncovered; [GdUnit4.TestSuiteAttribute()] public class Wrong {}')
                self.assertTrue(coverage.find_violations())
                suite.write_text('namespace Tests.Integration.Unlisted; [TestSuite] public class Wrong {}')
                self.assertTrue(coverage.find_violations())
                suite.write_text('namespace Tests { namespace Logic { [TestSuite, Other] public class Good {} } }')
                self.assertEqual([], coverage.find_violations())
                suite.write_text('namespace Tests.Uncovered; // [TestSuite]\npublic class Plain { string s = "[TestSuite]"; }')
                self.assertEqual([], coverage.find_violations())
                suite.write_text('namespace Tests.Uncovered { [TestSuite] public abstract class Base {} }')
                self.assertEqual([], coverage.find_violations())


    def test_runner_checkout_roots_normalized_not_different_errors(self):
        import harness_tests as runner
        a = "FileNotFoundError: missing 'C:\\\\repo\\\\.claude\\\\scratch\\\\a.json'"
        b = "FileNotFoundError: missing 'D:\\\\tmp\\\\harness_head_x\\\\.claude\\\\scratch\\\\a.json'"
        self.assertTrue(runner._is_pre_existing(a, b, 'C:/repo', 'D:/tmp/harness_head_x'))
        self.assertFalse(runner._is_pre_existing(a, b.replace('a.json', 'b.json'), 'C:/repo', 'D:/tmp/harness_head_x'))


    def test_V21_known_red_bounded(self):
        import harness_tests as runner
        with tempfile.TemporaryDirectory() as tmp, patch.object(runner, 'KNOWN_RED_LOG', str(Path(tmp)/'reds.jsonl')):
            for i in range(401):
                runner._record_known_red('proof', str(i), 'red', 'red')
            rows = Path(runner.KNOWN_RED_LOG).read_text().splitlines()
            self.assertLessEqual(len(rows), 400)
            self.assertEqual('400', json.loads(rows[-1])['head'])


    def test_runner_real_preexisting_root_comparison(self):
        import harness_tests as runner
        from test_rule_units import mkrepo, git, write, _rm
        tmp = tempfile.mkdtemp(prefix='j9_root_comparison_')
        proof = '.claude/tests/test_missing_evidence.py'
        source = 'from pathlib import Path\n(Path(__file__).resolve().parents[1]/"scratch/evidence.json").read_text()\n'
        try:
            root = mkrepo(tmp, 'repo', {proof: source})
            base = git(root, 'rev-parse', 'HEAD').strip()
            with patch.object(runner, 'STAMP_PATH', str(Path(root)/'.claude/logs/stamp.json')), patch.dict(os.environ, HARNESS_MACHINE_SLOTS='0', HARNESS_NO_PASS_CACHE='1'), contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertEqual(0, runner.run_scoped(root, [proof], base=base))
                self.assertIn('pre-existing', output.getvalue())
                write(root, proof, source.replace('evidence.json', 'different.json'))
                self.assertEqual(1, runner.run_scoped(root, [proof], base=base))
                self.assertIn('differently', output.getvalue())
        finally:
            _rm(tmp)


if __name__ == '__main__':
    unittest.main(verbosity=2)
