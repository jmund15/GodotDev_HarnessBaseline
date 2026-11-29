"""The one wall-clock case of the OpenCode CLI seat proof: `--check` finishes inside the 45 s the
PreToolUse hook allows. It shares the stub fixture of `test_opencode_run_sidecar.py`; its 25x headroom
over the 1.8 s it measures keeps it in the pool.
"""
import subprocess
import time
import unittest

from test_opencode_run_sidecar import BASH, LAUNCHER, ROOT, StubFixture


class StubSeatTiming(StubFixture):
    def test_check_finishes_within_hook_deadline(self):
        start = time.monotonic()
        result = subprocess.run([BASH, LAUNCHER, "--check", "-m", "test-cli"], cwd=ROOT, env=self.env,
                                text=True, capture_output=True, timeout=45)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("agent=sidecar-readonly", result.stdout)
        self.assertLess(time.monotonic() - start, 45)
        self.assertFalse(self.calls(), 'preflight must not request a model')


if __name__ == "__main__":
    unittest.main()
