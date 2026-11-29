"""Proof: RunPool.ps1 classifies an empty wrapper output as NO_OUTPUT and a complete one as GREEN

Drives the tool through `pwsh -NoProfile` on planted input under its own temp root: failure outcomes
(a deny or a non-zero exit) and success outcomes. Nothing launches Godot, dotnet or a test run.
"""
import os
import shutil
import sys
import tempfile

import _pwsh_drive

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
TOOL = os.path.join(REPO, ".claude", "scripts", "RunPool.ps1")
failures = []


def check(name, ok, detail=""):
    print(("ok   " if ok else "FAIL ") + name + (f" - {detail}" if detail and not ok else ""))
    if not ok:
        failures.append(name)


def drive(body, tmp, extra_env=None, tool=TOOL):
    return _pwsh_drive.drive(body, tmp, tool, extra_env)


def main(tmp):
    empty = "$r = ConvertFrom-WrapperOutput -Unit @{ label = 'u' } -Lines @() -ExitCode 0 -ElapsedSec 1; \"status=$($r.status)\"; if ($r.status -ne 'GREEN') { exit 3 }"
    rc, out, _ = drive(empty, tmp)
    check("no output is not green, exit 3", rc == 3 and "status=NO_OUTPUT" in out, f"rc={rc} {out!r}")
    trx = os.path.join(tmp, "u.trx")
    with open(trx, "w", encoding="utf-8", newline="\n") as f:
        f.write("<TestRun/>")
    done = ("$r = ConvertFrom-WrapperOutput -Unit @{ label = 'u' } -Lines @('STATUS=DONE', (\"TRX=\" + (Join-Path $env:PROOF_TMP 'u.trx')), 'Failed: 0, Passed: 3') "
            "-ExitCode 0 -ElapsedSec 1; \"status=$($r.status) passed=$($r.passed)\"")
    rc, out, _ = drive(done, tmp)
    check("a done run with a readable trx is GREEN", rc == 0 and "status=GREEN passed=3" in out, f"rc={rc} {out!r}")
    # A GdUnit hook can report as its own result row, which vstest's summary counts as a passed test. The rows are
    # cut from a real gate TRX.
    hook_trx = os.path.join(tmp, "hook.trx")
    with open(hook_trx, "w", encoding="utf-8", newline="\n") as f:
        f.write(
            '<TestRun xmlns="http://microsoft.com/schemas/VisualStudio/TeamTest/2010"><Results>'
            '<UnitTestResult testName="Game.Tests.Integration.UI.PanelTests.Host_HasHiddenPanel" outcome="Passed"></UnitTestResult>'
            '<UnitTestResult testName="[After].Host_HasHiddenPanel" outcome="Passed"></UnitTestResult>'
            '<UnitTestResult testName="Game.Tests.Integration.UI.PanelTests.Broadcaster_PublishesOnReady" outcome="Passed"></UnitTestResult>'
            '</Results></TestRun>')
    hooked = ("$r = ConvertFrom-WrapperOutput -Unit @{ label = 'u' } -Lines @('STATUS=DONE', (\"TRX=\" + (Join-Path $env:PROOF_TMP 'hook.trx')), 'Failed: 0, Passed: 3') "
              "-ExitCode 0 -ElapsedSec 1; \"status=$($r.status) passed=$($r.passed)\"")
    rc, out, _ = drive(hooked, tmp)
    check("a hook's result row is not counted as a passed test", rc == 0 and "status=GREEN passed=2" in out, f"rc={rc} {out!r}")
    hang = "(ConvertFrom-WrapperOutput -Unit @{ label = 'u' } -Lines @('x') -ExitCode 124 -ElapsedSec 1).status"
    rc, out, _ = drive(hang, tmp)
    check("exit 124 is a HANG", rc == 0 and "HANG" in out, f"rc={rc} {out!r}")
    # The wrapper's LOCK_TIMEOUT line names the lock family that starved it; the pool's result is the only thing the
    # owner sees, so the family has to survive the read.
    locked = ("$r = ConvertFrom-WrapperOutput -Unit @{ label = 'u' } -Lines @('STATUS=LOCK_TIMEOUT  label=u  lock=machine-slots  (a peer held machine-slots > 3000000ms)') "
              "-ExitCode 125 -ElapsedSec 3001; \"status=$($r.status) lock=$($r.lock)\"")
    rc, out, _ = drive(locked, tmp)
    check("a lock timeout carries the lock family it waited on", rc == 0 and "status=LOCKED lock=machine-slots" in out, f"rc={rc} {out!r}")
    unlocked = ("$r = ConvertFrom-WrapperOutput -Unit @{ label = 'u' } -Lines @('STATUS=DONE', 'Failed: 0, Passed: 1') -ExitCode 0 -ElapsedSec 1; "
                "\"lock=[$($r.lock)]\"")
    rc, out, _ = drive(unlocked, tmp)
    check("a run that took its locks names no lock family", rc == 0 and "lock=[]" in out, f"rc={rc} {out!r}")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="RunPool-proof-") as tmp:
        main(tmp)
    print("FAILED: " + ", ".join(failures) if failures else "all passed")
    sys.exit(1 if failures else 0)
