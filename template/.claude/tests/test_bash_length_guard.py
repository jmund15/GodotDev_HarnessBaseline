#!/usr/bin/env python3
"""Re-runnable proof for hooks/bash_length_guard.py, driven through the real dispatcher.

Deny arm: a Bash command longer than the tool's 8191-character cut, heredoc or not, quoted or not; the deny
names the write-to-file route and its rule's home.
Route arms: the deny names the route the caller can take. A caller holding the Write tool (the main session, a
sidecar or native agent whose tool list has it) is told to write the file with it; one without it (a review-kind
sidecar, a native `lane-review` agent) is told to append the content in parts under the cap; a delegate whose tools
no fact shows gets both.
Must-allow arms: a command at the limit, a short quoted heredoc mixing a quote with a backtick, a plain heredoc,
a here-string, and a non-Bash tool.

    python3 .claude/tests/test_bash_length_guard.py
"""
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
HOOKS_DIR = os.path.normpath(os.path.join(HERE, "..", "hooks"))
REPO = os.path.normpath(os.path.join(HERE, "..", ".."))
DISPATCH = os.path.join(HOOKS_DIR, "pre_bash_dispatch.py")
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


DELEGATE_ENV = ("CLAUDE_CODE_SIDECAR", "CLAUDE_CODE_SIDECAR_KIND", "CLAUDE_CODE_ENTRYPOINT")


def run_dispatch(payload_text, env_extra=None):
    """The dispatcher on `payload_text`, outside every delegate unless `env_extra` places it in one."""
    env = {k: v for k, v in os.environ.items() if k not in DELEGATE_ENV}
    env.update(env_extra or {})
    return subprocess.run([sys.executable, DISPATCH], input=payload_text, capture_output=True,
                          text=True, timeout=120, encoding="utf-8", cwd=REPO, env=env)


WRITE_ROUTE = "with the Write tool"
PARTS_ROUTE = "in parts"
SIDECAR = {"CLAUDE_CODE_SIDECAR": "1"}

# (label, payload extras, env extras, wants the Write route, wants the append-in-parts route)
ROUTES = [
    ("route: main session holds Write", {}, {}, True, False),
    ("route: author sidecar holds Write", {}, dict(SIDECAR, CLAUDE_CODE_SIDECAR_KIND="author"), True, False),
    ("route: reviewer sidecar lacks Write", {}, dict(SIDECAR, CLAUDE_CODE_SIDECAR_KIND="reviewer"), False, True),
    ("route: sidecar of no known kind gets both", {}, dict(SIDECAR, CLAUDE_CODE_SIDECAR_KIND="nosuchkind"),
     True, True),
    ("route: native lane-review agent lacks Write", {"agent_id": "a1", "agent_type": "lane-review"}, {}, False, True),
    ("route: native lane-author agent holds Write", {"agent_id": "a1", "agent_type": "lane-author"}, {}, True, False),
    ("route: native agent with no agent file gets both", {"agent_id": "a1", "agent_type": "job-x-author"}, {},
     True, True),
]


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


def main():
    failures = []
    for label, command, want in CASES:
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

    reason = decision(run_dispatch(json.dumps({"tool_name": "Bash", "tool_input": {"command": CASES[0][1]},
                                               "cwd": REPO})))[1]
    if ".claude/scratch" not in reason or "CLAUDE.core.md" not in reason:
        failures.append("deny does not name the write-to-file path and its rule's home: %r" % reason[:300])

    for label, extra, env_extra, want_write, want_parts in ROUTES:
        payload = dict({"tool_name": "Bash", "tool_input": {"command": CASES[0][1]}, "cwd": REPO}, **extra)
        text = decision(run_dispatch(json.dumps(payload), env_extra))[1]
        got = (WRITE_ROUTE in text, PARTS_ROUTE in text)
        if got != (want_write, want_parts):
            failures.append("%s: expected (write, parts)=%s, got %s: %r" % (label, (want_write, want_parts), got,
                                                                           text[:400]))
        else:
            print("ok   %s" % label)

    other = json.dumps({"tool_name": "Read", "tool_input": {"file_path": "x"}, "cwd": REPO})
    if decision(run_dispatch(other))[0] == "deny":
        failures.append("non-Bash tool got the length deny")

    for line in failures:
        print("FAIL " + line)
    print("%d/%d cases passed" % (len(CASES) + len(ROUTES) + 2 - len(failures), len(CASES) + len(ROUTES) + 2))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
