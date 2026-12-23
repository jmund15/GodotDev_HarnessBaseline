#!/usr/bin/env python3
"""Re-runnable proof for tools/self_improvement_due.py: the SessionStart line that says `/autolearn` is due.

Builds a fixture `.claude`-shaped tree with planted `review-by` markers, runs the tool as a
subprocess and asserts on stdout and the exit code. The tool reads no archive, stamp or candidates file, so an
empty root is the control case.

    python3 .claude/tests/test_self_improvement_due.py
"""
import datetime
import json
import os
import re
import subprocess
import sys
import tempfile

sys.stdout.reconfigure(encoding="utf-8")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOL = os.path.join(ROOT, "tools", "self_improvement_due.py")
TODAY_ISO = datetime.date.today().isoformat()

FAILURES = []


def check(label, condition, detail=""):
    if condition:
        print("  ok   " + label)
    else:
        print("  FAIL " + label + ((" — " + detail) if detail else ""))
        FAILURES.append(label)


def run(base, *args, env=None):
    cmd = [sys.executable, TOOL, "--root", base, "--today", TODAY_ISO] + list(args)
    return subprocess.run(cmd, capture_output=True, text=True, env=env)


def write_text(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)


def empty_root_cases():
    with tempfile.TemporaryDirectory() as base:
        proc = run(base, "--line")
        check("an empty root prints no line and exits 0", proc.returncode == 0 and proc.stdout.strip() == "",
              repr(proc.stdout))
        proc = run(base)
        check("report mode exits 0 and reads reviews as live",
              proc.returncode == 0 and re.search(r"^reviews:\s+live", proc.stdout, re.M)
              and "evidence" not in proc.stdout, proc.stdout)
        check("no report row names a retired command or stamp", "eval_dashboard" not in proc.stdout
              and "candidates" not in proc.stdout, proc.stdout)
        bad = subprocess.run([sys.executable, TOOL, "--stamp"], capture_output=True, text=True)
        check("the retired --stamp flag is an unknown flag (exit 2)", bad.returncode == 2, str(bad.returncode))


def review_cases():
    """Five expired review-by triggers in the review scope make the line due, naming /autolearn."""
    with tempfile.TemporaryDirectory() as base:
        rules = os.path.join(base, "rules")
        for i in range(5):
            write_text(os.path.join(rules, "r%d.md" % i), "Rule.\n\n<!-- retire-when: review-by: 2020-01-01 -->\n")

        proc = run(base, "--line")
        line = proc.stdout.strip()
        check("five expired reviews: the line names them and /autolearn",
              "5 instruction reviews past their review-by date (run /autolearn)" in line, repr(line))
        check("the line holds one line", line.startswith("Self-improvement due:") and "\n" not in line, repr(line))
        proc = run(base)
        check("report mode prints a DUE reviews row", re.search(r"^reviews:\s+DUE", proc.stdout, re.M) is not None,
              proc.stdout)

        os.remove(os.path.join(rules, "r4.md"))
        proc = run(base, "--line")
        check("four expired reviews leave the line empty", proc.stdout.strip() == "", repr(proc.stdout))
        proc = run(base)
        check("report mode prints a live reviews row", re.search(r"^reviews:\s+live", proc.stdout, re.M) is not None,
              proc.stdout)


def main():
    if not os.path.exists(TOOL):
        raise SystemExit("RED: %s does not exist" % TOOL)
    empty_root_cases()
    review_cases()

    print()
    if FAILURES:
        print("FAILED %d case(s): %s" % (len(FAILURES), ", ".join(FAILURES)))
        return 1
    print("PASS — self_improvement_due.py proof green")
    return 0


if __name__ == "__main__":
    sys.exit(main())
