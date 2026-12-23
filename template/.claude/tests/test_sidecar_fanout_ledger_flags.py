#!/usr/bin/env python3
"""Proof: a review launch with ledger flags but no reviewed-file map is refused at launch.

Without --ledger-blobs or a --fold-subject, `post_check` finds no file to record and fails
the run only after every seat has spent (`ledger-record-failed: the review names no reviewed file`).
Run: python3 .claude/tests/test_sidecar_fanout_ledger_flags.py
"""
import subprocess
import sys
import tempfile
from pathlib import Path

TOOL = Path(__file__).resolve().parents[1] / "tools" / "review_panel.py"
FAILS = []
LEDGER = ["--ledger-stage", "candidate", "--ledger-subject", "session:x", "--ledger-roster", "r.json"]


def check(ok, label):
    print(("  PASS  " if ok else "  FAIL  ") + label)
    if not ok:
        FAILS.append(label)


def launch(cwd, *extra):
    done = subprocess.run([sys.executable, str(TOOL), "jobs.json", *LEDGER, *extra], cwd=str(cwd),
                          capture_output=True, text=True, encoding="utf-8", errors="replace")
    return done.returncode, done.stdout + done.stderr


def main():
    with tempfile.TemporaryDirectory(prefix="ledger flags ") as raw:
        cwd = Path(raw)
        rc, text = launch(cwd)
        check(rc == 2 and "--ledger-blobs" in text and "--fold-subject" in text,
              "ledger flags without a reviewed-file map exit 2 naming the two flags (rc=%r) %s" % (rc, text[-300:]))
        rc, text = launch(cwd, "--ledger-blobs", "b.json")
        check("reviewed-file map" not in text, "--ledger-blobs satisfies the check (%s)" % text[-200:])
        for retired, named in (("--ledger-scope-json", "--ledger-blobs"), ("--no-new-decision", "none"),
                               ("--ledger-premise-commits", "none")):
            rc, text = launch(cwd, retired, "x")
            check(rc == 2 and retired in text and named in text,
                  "%s is retired and names its replacement (rc=%r) %s" % (retired, rc, text[-200:]))
    for old in (["--review"], ["--review-close"], ["--fold-alias", "a"], ["--ledger-stage", "s"]):
        done = subprocess.run([sys.executable, str(TOOL.with_name("sidecar_fanout.py")), "jobs.json", *old],
                              capture_output=True, text=True, encoding="utf-8", errors="replace")
        check(done.returncode == 2 and "review_panel.py" in done.stderr,
              "the launcher refuses %s and names the review tool (rc=%r) %s" % (old[0], done.returncode, done.stderr[-200:]))
    print("\ntest_sidecar_fanout_ledger_flags: %d failed" % len(FAILS))
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
