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
from unittest import mock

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

    def test_a_quiet_job_waiting_for_a_lane_is_not_stalled(self):
        import machine_slots
        import sidecar_fanout as fanout
        with tempfile.TemporaryDirectory() as temp:
            record = Path(temp) / 'seat.record.json'
            journal = Path(str(record) + '.journal.jsonl')
            started = json.dumps(
                {"event": "started", "launchId": "L-1", "pid": os.getpid(), "winpid": os.getpid()}) + "\n"
            stalled = json.dumps({"event": "stalled", "idle": 900}) + "\n"

            def watched(stall):
                return json.dumps({"event": "child-started", "stall": stall}) + "\n"

            stream = Path(temp) / 'seat.stream'
            stream.write_text('{"type": "assistant"}\n')
            os.utime(stream, (0, 0))

            def state(waiting, rows):
                journal.write_text(rows)
                output = io.StringIO()
                with mock.patch.object(machine_slots, 'waiting_tags', return_value=waiting), \
                        contextlib.redirect_stdout(output):
                    fanout.print_status(temp)
                return output.getvalue().split()[1]

            self.assertEqual(state({machine_slots.job_wait_tag('L-1')}, started + stalled), 'waiting-lane')
            self.assertEqual(state(set(), started + stalled), 'stalled')
            self.assertEqual(state(set(), started + watched(900)), 'working',
                             'the runner, past its own limit, journaled no stall: it sees CPU work')
            for rows, why in ((started, 'the child never started'), (started + watched(0), 'nobody watches for a stall'),
                              (started + watched(3600), 'the runner has not waited its own limit yet')):
                self.assertEqual(state(set(), rows), 'stalled', why)


if __name__ == '__main__':
    unittest.main()
