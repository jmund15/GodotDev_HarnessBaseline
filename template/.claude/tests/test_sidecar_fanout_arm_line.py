#!/usr/bin/env python3
"""A detached fan-out tells its caller to arm the session watcher only while none of the session's is live: a session
watcher already covers every job it launches, and a second arm is denied. Stubs the driver launch (Popen); the
watcher liveness read is the real one over a planted hook state."""
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
sys.path.insert(0, str(TOOLS.parent / "hooks"))
import _bounded_run  # noqa: E402
import sidecar_fanout as sf  # noqa: E402
import job_state  # noqa: E402
import watch_records  # noqa: E402


class ArmLine(unittest.TestCase):
    def detach(self, watchers):
        with tempfile.TemporaryDirectory() as tmp:
            sid = str(uuid.uuid4())
            state = Path(tmp) / "state"
            state.mkdir()
            if watchers is not None:
                (state / (sid[:8] + ".json")).write_text(json.dumps({"sidecar_watchers": watchers}), encoding="utf-8")
            jobs = Path(tmp) / "jobs.json"
            jobs.write_text("{}", encoding="utf-8")
            env = {"HARNESS_HOOK_STATE_DIR": str(state), "CLAUDE_CODE_SESSION_ID": sid}
            out = io.StringIO()
            with mock.patch.dict(os.environ, env), mock.patch.object(_bounded_run, "start_outside_tree") as start, \
                    contextlib.redirect_stdout(out):
                start.return_value.pid = 4242
                self.assertEqual(sf.detach_driver([str(jobs), "--detach"], str(jobs), tmp), 0)
            return out.getvalue()

    def test_no_watcher_prints_the_arm_call(self):
        out = self.detach(None)
        self.assertIn("fan-out detached: driver pid 4242;", out)
        self.assertIn(watch_records.ARM_COMMAND, out)

    def test_a_live_session_watcher_prints_no_arm_call(self):
        out = self.detach([{"process": job_state.process_line(), "records": [], "session": True}])
        self.assertIn("fan-out detached: driver pid 4242;", out)
        self.assertNotIn(watch_records.ARM_COMMAND, out)
        self.assertIn("session watcher of yours is armed", out)

    def test_a_watcher_whose_process_ended_still_prints_the_arm_call(self):
        gone = "2020-01-01T00:00:00Z winpid=999999 pid=999999"
        out = self.detach([{"process": gone, "records": [], "session": True}])
        self.assertIn(watch_records.ARM_COMMAND, out)


if __name__ == "__main__":
    unittest.main()
