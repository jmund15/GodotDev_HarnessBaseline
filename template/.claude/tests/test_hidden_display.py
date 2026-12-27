#!/usr/bin/env python3
"""Proof for .claude/scripts/hidden_display.py: a command run through it behaves as it does alone, and on Windows its
windows open on a desktop the caller does not see. Real child processes; no engine."""
import os
import subprocess
import sys
import unittest
from pathlib import Path

RUNNER = str(Path(__file__).resolve().parents[1] / "scripts" / "hidden_display.py")
DESKTOP_NAME = """
import ctypes
user, kernel = ctypes.windll.user32, ctypes.windll.kernel32
user.GetThreadDesktop.restype = ctypes.c_void_p
name = ctypes.create_unicode_buffer(200)
user.GetUserObjectInformationW(ctypes.c_void_p(user.GetThreadDesktop(kernel.GetCurrentThreadId())), 2, name, 400, None)
print(name.value)
"""


def run(*command, text=""):
    return subprocess.run([sys.executable, *command], input=text, capture_output=True, text=True, timeout=60)


class HiddenDisplay(unittest.TestCase):
    def test_a_command_keeps_its_arguments_stdio_and_exit_code(self):
        code = "import sys; print(sys.argv[1:], sys.stdin.read()); print('err', file=sys.stderr); sys.exit(7)"
        done = run(RUNNER, sys.executable, "-c", code, "a b", "", 'c"d', text="in")
        self.assertEqual((done.returncode, done.stdout.strip(), done.stderr.strip()),
                         (7, repr(["a b", "", 'c"d']) + " in", "err"))

    @unittest.skipUnless(os.name == "nt", "only Windows has desktops")
    def test_a_crash_keeps_its_ntstatus(self):
        crash = "import os; os._exit(0xC0000005 - 0x100000000)"
        self.assertEqual(run(RUNNER, sys.executable, "-c", crash).returncode, run("-c", crash).returncode)

    @unittest.skipUnless(os.name == "nt", "only Windows has desktops")
    def test_the_command_ends_when_the_runner_is_killed(self):
        code = "import time; print('up', flush=True); time.sleep(60)"
        runner = subprocess.Popen([sys.executable, RUNNER, sys.executable, "-c", code], stdout=subprocess.PIPE, text=True)
        self.assertEqual(runner.stdout.readline().strip(), "up")
        runner.kill()
        # The command holds the pipe's other end, so this read times out while it lives.
        runner.communicate(timeout=30)

    @unittest.skipUnless(os.name == "nt", "only Windows has desktops")
    def test_the_command_and_what_it_starts_are_on_another_desktop(self):
        nested = "import subprocess, sys; subprocess.run([sys.executable, '-c', sys.argv[1]])"
        mine = run("-c", DESKTOP_NAME).stdout.strip()
        for command in (["-c", DESKTOP_NAME], ["-c", nested, DESKTOP_NAME]):
            theirs = run(RUNNER, sys.executable, *command).stdout.strip()
            self.assertTrue(theirs)
            self.assertNotEqual(theirs, mine)


if __name__ == "__main__":
    unittest.main()
