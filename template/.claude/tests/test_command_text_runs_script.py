#!/usr/bin/env python3
"""`runs_script` is True only when a segment executes the named script, never when the command merely names it."""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "hooks"))

from _command_text import runs_script  # noqa: E402

W = "watch_records.py"
CASES = [
    ("python run", "python3 .claude/tools/watch_records.py --session --wake", W, None, True),
    ("cd then run", 'cd "C:/x y" && python3 .claude/tools/watch_records.py --session --wake', W, None, True),
    ("py launcher, windows path", r'py "C:\repo\.claude\tools\watch_records.py" --wake', W, None, True),
    ("env prefix and nohup", "FOO=1 nohup python .claude/tools/watch_records.py --session", W, None, True),
    ("python option before the script", "python3 -u .claude/tools/watch_records.py --session --wake", W, None, True),
    ("python option with a value", "python -X utf8 .claude/tools/watch_records.py --session", W, None, True),
    ("python -c naming the script", "python3 -c 'print(1)' .claude/tools/watch_records.py", W, None, False),
    ("direct run","./watch_records.py --session", W, None, True),
    ("flag required and present", "python3 .claude/tools/watch_records.py --session --wake", W, "--session", True),
    ("flag required and absent", "python3 .claude/tools/watch_records.py --ids a", W, "--session", False),
    ("path argument of a proof run", "python3 .claude/scripts/harness_tests.py --proofs-for .claude/tools/watch_records.py",
     W, None, False),
    ("read of the file", "grep -n wake_loop .claude/tools/watch_records.py", W, None, False),
    ("quoted data", "echo 'python3 .claude/tools/watch_records.py --session; done'", W, None, False),
    ("heredoc body", "cat > f.txt <<'EOF'\npython3 .claude/tools/watch_records.py --session\nEOF", W, None, False),
    ("other script", "python3 .claude/tools/wake_digest.py --session", W, None, False),
    # A wrapper word or a shell body runs the script the same way: the class is "executes", never one spelling of it.
    ("env wrapper", "env python3 .claude/tools/watch_records.py --session", W, None, True),
    ("absolute env with an assignment", "/usr/bin/env FOO=1 python3 .claude/tools/watch_records.py --session", W, None, True),
    ("command and time wrappers", "time command python3 .claude/tools/watch_records.py --session", W, None, True),
    ("sudo and setsid wrappers", "setsid sudo python3 .claude/tools/watch_records.py --session", W, None, True),
    ("bash -c body", "bash -c 'python3 .claude/tools/watch_records.py --session'", W, None, True),
    ("eval body", 'eval "python3 .claude/tools/watch_records.py --session"', W, None, True),
    ("command substitution body", "echo $(python3 .claude/tools/watch_records.py --session)", W, None, True),
    ("a long flag with an attached value", "python3 .claude/tools/watch_records.py record --file=/tmp/x.jsonl", W, "--file", True),
    ("a different long flag is not it", "python3 .claude/tools/watch_records.py record --filter=x", W, "--file", False),
    ("a wrapped read of the file", "env grep -n wake_loop .claude/tools/watch_records.py", W, None, False),
    ("a shell body that reads the file", "bash -c 'cat .claude/tools/watch_records.py'", W, None, False),
    ("a wrapper word inside quoted data", "echo 'env python3 .claude/tools/watch_records.py'", W, None, False),
]

fails = 0
for name, command, script, flag, want in CASES:
    got = runs_script(command, script, flag=flag)
    print(("  PASS " if got == want else "  FAIL ") + name + ("" if got == want else ": got %r" % got))
    fails += got != want
print("ALL PASS" if not fails else "%d FAILURE(S)" % fails)
sys.exit(1 if fails else 0)
