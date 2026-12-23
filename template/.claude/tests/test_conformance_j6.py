"""Executed dispatch/watch conformance cases; no provider calls. The TaskStop cases are rows of
`tests/floor/test_floor_kill.py` (`RUNNING_LAUNCHES`)."""
import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / '.claude/tools'), str(ROOT / '.claude/hooks'), str(ROOT / '.claude/tests')]


class DispatchInterfaceTests(unittest.TestCase):
    def test_help_without_stdin(self):
        result = subprocess.run([sys.executable, str(ROOT / '.claude/hooks/dispatch_table.py'), '--help'],
                                stdin=subprocess.DEVNULL, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0)
        self.assertIn('usage:', result.stdout.lower())
        self.assertNotIn('JSONDecodeError', result.stderr)


class TerminalStatusTests(unittest.TestCase):
    def test_output_cap_is_incomplete(self):
        import sidecar_fanout as fanout
        with tempfile.TemporaryDirectory() as temp:
            record = Path(temp) / 'seat.record.json'
            record.write_text(json.dumps({'stopReason': 'output-cap'}))
            Path(str(record) + '.journal.jsonl').write_text('{"event": "ended", "code": 1}\n')
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                self.assertEqual(fanout.print_status(temp), 0)
            self.assertIn('incomplete', output.getvalue())
            self.assertIn('output-cap', output.getvalue())
            self.assertNotIn('finished', output.getvalue())


if __name__ == '__main__':
    unittest.main()
