"""The OpenCode CLI seat's `--check` case that once measured its wall time: `--check` answers without
requesting a model, which is what keeps it inside the PreToolUse hook's deadline. It shares the stub
fixture of `test_opencode_run_sidecar.py`; the case asserts the decision, never an elapsed time.
"""
import subprocess
import unittest

from test_opencode_run_sidecar import BASH, LAUNCHER, ROOT, StubFixture


class StubSeatTiming(StubFixture):
    def test_check_answers_without_requesting_a_model(self):
        result = subprocess.run([BASH, LAUNCHER, "--check", "-m", "test-cli"], cwd=ROOT, env=self.env,
                                text=True, capture_output=True, timeout=180)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("agent=sidecar-readonly", result.stdout)
        self.assertFalse(self.calls(), 'preflight must not request a model')


if __name__ == "__main__":
    unittest.main()
