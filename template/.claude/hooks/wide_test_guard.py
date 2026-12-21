#!/usr/bin/env python3
"""
Hook: PreToolUse on Bash|PowerShell -- a wide test run starts only in a `gate` job.

Class: process guard, blocking from its first commit because the owner asked for a blocking guard after two
text fixes failed. The instruction it backs is
`orchestration` §4 and `guards/author.md`: a job runs the checks its rails name, and a wider run is
the gate kind's. Weakness compensated: writer jobs looping the whole regression gate or an entire
spec suite for a one-line fix, which text fixes for the same choice did not stop.

Wide is data: `gate_cadence.wide` in the adaptation files holds one row per runner (an invocation
regex, its exempt arguments, an optional narrow rule), read through `hooks/_wide_runs.py`. The match
is the invocation, never the noun, so `grep`, `cat` or a bare name in prose never denies. A malformed
row fails closed: its validation error is the deny reason.

Admitted callers: the root session (`in_delegate` false), a native job whose
payload `agent_type` is the gate kind's `agentType`, and a sidecar whose `CLAUDE_CODE_SIDECAR_KIND` is
`gate`. The `agentType` is read from `guards/tool_profiles.json`'s gate row, and an unreadable table
refuses a native job with that cause. Every other caller, an unknown type included, is refused.

Reach: `hooks/_wide_runs.py`'s -- the code the command holds as typed (`hooks/_shell_code.py`: every body a
program runs, a heredoc or stdin a shell reads included, and the files the command writes and runs), Python `-c` and
`.py` literal process calls, and launched scripts to depth 2. A heredoc a program reads as data is no code. Not seen
from the hook: a command built at run time, and a script chain deeper than the scan.

`--command "<invocation>" [--cwd <dir>]` asks the same question from a runner script's entry check, for runs
that host no Claude hooks: exit 2 and the reason on stdout when refused, else 0. `--cwd` names the checkout the
command runs in, so a declared-narrow filter reads its test class from `-Repo` rather than the guard's own cwd.

Fail posture: a crash here reports the lost check through additionalContext and admits the call.
Retirement: delegate transcripts show no non-gate wide-run attempt and no denial naming
`wide_test_guard` since the `Your checks` line shipped.
Proof: `.claude/tests/test_wide_test_guard.py`.
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(ROOT, ".claude", "tools"))

import _wide_runs  # noqa: E402
import adaptation  # noqa: E402
from _shell_lex import base, command_index  # noqa: E402
from _shell_code import walk  # noqa: E402

ADMIT_VAR = "HARNESS_WIDE_RUN_ADMITTED"


def _table():
    """The kinds table. Raises when it cannot be read: a native job's gate type comes from its gate row."""
    import tool_profiles
    return tool_profiles.load_table()


def _checks(root):
    data = adaptation.get(os.path.join(root, ".claude"), "gate_cadence")
    return [row for row in data.get("slice") or [] if isinstance(row, str) and row.strip()]


def deny_text(wide, checks):
    shown = "; ".join(run["runner"] for run in wide[:3]) + ("; ..." if len(wide) > 3 else "")
    text = ["Wide test run refused: %s -- %s." % (shown, wide[0]["reason"])]
    if checks:
        text.append("Your checks: " + " | ".join(checks) + ".")
    text.append("A wide run starts only in a `gate` job: dispatch one. Canon: `orchestration` §4; "
                "guards/author.md.")
    return " ".join(text)


ASSIGNERS = frozenset(("export", "declare", "local", "typeset", "readonly", "set"))


def sets_admit(command):
    """True when a segment of `command`, or of any body it runs, assigns the entry-check variable where the shell
    assigns: a `NAME=1` prefix of the command (inline, or after `env`), a `NAME=1` argument of `export`, `declare`,
    `local`, `typeset`, `readonly` or `set`, a `$env:NAME = 1` command or a `SetEnvironmentVariable` call. The `.ps1`
    entry points set it after their own check so nested entry points skip a second one; a job that sets it first skips
    every check behind a script the hook cannot read. Reading the name (`grep NAME=1`, `echo NAME=1`, `echo $NAME`)
    assigns nothing."""
    name = ADMIT_VAR.lower()
    for _kind, _text, segments, _depth in walk(command):
        for segment in segments:
            tokens = [word.value for word in segment.words]
            words = [token.lower() for token in tokens]
            at = command_index(tokens)
            if any(word.startswith(name + "=") for word in words[:at]):
                return True
            if at < len(words):
                program = base(tokens[at])
                if program in ASSIGNERS and any(word.startswith(name + "=") for word in words[at + 1:]):
                    return True
                head = words[at]
                bare = head.split(":", 1)[-1] if head.startswith(("$env:", "env:")) else None
                if bare is not None and (bare.startswith(name + "=") or (bare == name and words[at + 1:at + 2]
                                                                         and words[at + 1].startswith("="))):
                    return True
            for index, word in enumerate(words):
                if "setenvironmentvariable" in word and name in " ".join(words[index:index + 2]):
                    return True
    return False


def hook(payload):
    if payload.get("tool_name") not in ("Bash", "PowerShell"):
        return None
    command = (payload.get("tool_input") or {}).get("command") or ""
    root = ROOT
    wide = _wide_runs.classify(command, payload.get("cwd") or os.getcwd(), root)
    if sets_admit(command):
        wide = wide + [{"runner": ADMIT_VAR, "reason": "it sets %s, which the runner scripts set after their own entry "
                        "check, so setting it first skips that check" % ADMIT_VAR}]
    if not wide:
        return None
    sidecar = str(os.environ.get("CLAUDE_CODE_SIDECAR") or "").strip()
    native = not sidecar and str(payload.get("agent_id") or "").strip()
    table = None
    if native:
        try:
            table = _table()
        except Exception as exc:  # noqa: BLE001 - a native job's admission needs the table; refuse, not guess
            return ("Wide test run refused: the gate kind's `agentType` is read from "
                    "`guards/tool_profiles.json`, which could not be read (%s: %s). Repair the table; a "
                    "native job is admitted only as that row's agent type." % (type(exc).__name__, exc))
    if _wide_runs.gate_caller(payload, os.environ, table):
        return None
    return deny_text(wide, _checks(root))


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["--command"]:
        # A runner script's entry check, for runs that host no Claude hooks: the same verdict,
        # as exit 2 with the reason on stdout. The caller obeys the exit code, so a call this mode
        # cannot read fails closed.
        args, cwd = argv[1:], os.getcwd()
        if len(args) >= 2 and args[-2] == "--cwd":
            cwd = args[-1]
            args = args[:-2]
        if len(args) != 1:
            print('wide_test_guard --command takes the whole command as one quoted argument, '
                  'with an optional --cwd <dir> for the checkout it runs in')
            return 2
        reason = hook({"tool_name": "Bash", "tool_input": {"command": args[0]}, "cwd": cwd})
        if reason:
            print(reason)
            return 2
        return 0
    try:
        reason = hook(json.load(sys.stdin))
    except Exception as exc:  # noqa: BLE001 - a lost check is reported, not silent
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext":
              "wide_test_guard failed (%s: %s); the wide-run check did not run." % (type(exc).__name__, exc)}}))
        return 0
    if reason:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                                  "permissionDecisionReason": reason}}))
    else:
        print("{}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
