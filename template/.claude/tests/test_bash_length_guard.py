#!/usr/bin/env python3
"""Re-runnable proof for hooks/bash_length_guard.py, driven through the real dispatcher.

Deny arm, Windows only: a Bash command longer than the tool's 8191-character cut there, heredoc or not, quoted or
not; the deny names the write-to-file route and its rule's home. Elsewhere the same commands pass, because no cut exists.
Route arm: the deny names both routes, so a caller with no Write tool has a next step.
Must-allow arms: a command at the limit, a short quoted heredoc mixing a quote with a backtick, a plain heredoc,
a here-string, and a non-Bash tool.

    python3 .claude/tests/test_bash_length_guard.py
"""
import contextlib
import io
import json
import os
import subprocess
import sys
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
HOOKS_DIR = os.path.normpath(os.path.join(HERE, "..", "hooks"))
REPO = os.path.normpath(os.path.join(HERE, "..", ".."))
DISPATCH = os.path.join(HOOKS_DIR, "pre_bash.py")
sys.path.insert(0, HOOKS_DIR)
import bash_length_guard  # noqa: E402
LIMIT = 8191

BT = "`"
NL = "\n"


def padded(prefix, suffix, total):
    """`prefix` + filler lines + `suffix`, exactly `total` characters."""
    filler = total - len(prefix) - len(suffix)
    body = ("# pad" + NL) * (filler // 6 + 1)
    return prefix + body[:filler] + suffix


def hazard_body():
    return 'print("it' + "'" + "s " + BT + "date" + BT + '")'


CASES = [
    ("deny: quoted heredoc past the limit",
     padded("python3 - <<'EOF'" + NL + hazard_body() + NL, NL + "EOF", LIMIT + 1), True),
    ("deny: plain heredoc past the limit, no hazard",
     padded("cat <<'EOF' > out.txt" + NL, NL + "EOF", LIMIT + 400), True),
    ("deny: long command with no heredoc",
     padded("echo start" + NL, NL + "echo end", LIMIT + 1), True),
    ("allow: command exactly at the limit",
     padded("cat <<'EOF' > out.txt" + NL + hazard_body() + NL, NL + "EOF", LIMIT), False),
    ("allow: short quoted heredoc mixing a quote and a backtick",
     "python3 - <<'EOF'" + NL + hazard_body() + NL + "EOF", False),
    ("allow: short plain heredoc",
     "python3 - <<EOF" + NL + hazard_body() + NL + "EOF", False),
    ("allow: here-string",
     'grep -c <<< "it' + "'" + "s " + BT + 'x' + BT + '" file', False),
]


def run_dispatch(payload_text):
    return subprocess.run([sys.executable, DISPATCH], input=payload_text, capture_output=True,
                          text=True, encoding="utf-8", cwd=REPO)


def decision(proc):
    """(permissionDecision, reason) of the dispatcher's output; ("", "") when it emits none."""
    text = proc.stdout.strip()
    if not text:
        return "", ""
    try:
        parsed = json.loads(text)
    except ValueError:
        return "<unparseable stdout>", ""
    hso = parsed.get("hookSpecificOutput", {}) if isinstance(parsed, dict) else {}
    return hso.get("permissionDecision", "") or "", hso.get("permissionDecisionReason", "") or ""


def guard_reason(command, cuts):
    """The guard's own deny reason for `command` on a machine whose Bash tool does (`cuts`) or does not cut."""
    out = io.StringIO()
    payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": command}, "cwd": REPO})
    with patch.object(bash_length_guard, "CUTS", cuts), patch.object(sys, "stdin", io.StringIO(payload)), \
            contextlib.redirect_stdout(out):
        bash_length_guard.main()
    if not out.getvalue().strip():
        return ""
    return json.loads(out.getvalue())["hookSpecificOutput"]["permissionDecisionReason"]


def main():
    failures = []
    for label, command, over in CASES:
        for cuts in (True, False):
            where = "where the tool cuts" if cuts else "where it does not"
            if bool(guard_reason(command, cuts)) != (over and cuts):
                failures.append("%s, %s: wrong decision" % (label, where))
            else:
                print("ok   %s, %s" % (label, where))
        want = over and os.name == "nt"
        payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": command}, "cwd": REPO})
        proc = run_dispatch(payload)
        if proc.returncode not in (0, 2):
            failures.append("CRASH %s: exit %s %s" % (label, proc.returncode, proc.stderr[-400:]))
            continue
        denied = decision(proc)[0] == "deny"
        if denied != want:
            failures.append("%s: expected deny=%s, got %s" % (label, want, denied))
        else:
            print("ok   %s" % label)

    reason = guard_reason(CASES[0][1], True)
    for part in (".claude/scratch", "CLAUDE.core.md", "with the Write tool", "in parts"):
        if part not in reason:
            failures.append("deny does not name %r: %r" % (part, reason[:400]))

    other = json.dumps({"tool_name": "Read", "tool_input": {"file_path": "x"}, "cwd": REPO})
    if decision(run_dispatch(other))[0] == "deny":
        failures.append("non-Bash tool got the length deny")

    for line in failures:
        print("FAIL " + line)
    print("%d failure(s)" % len(failures))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
